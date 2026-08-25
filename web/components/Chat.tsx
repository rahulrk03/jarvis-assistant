"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { Message, Model, Skill } from "@/lib/types";
import { applyToParts, streamChat, type Attachment } from "@/lib/stream";
import { flushNarration, initVoice, isSpeaking, isVoiceEnabled, narrate, narrateTool, onSpeakingChange, resetNarration, setVoiceEnabled, setVoiceSkill, setVoiceState, speak, speakThinking } from "@/lib/voice";
import { cancelListening, initMic, startListening, startWake, stopListening, stopWake, wakeSupported } from "@/lib/mic";
import { ensureNotifyPermission, notifyDone } from "@/lib/notify";
import { sfxApproval, sfxError, sfxSuccess, sfxType, sfxWake } from "@/lib/sfx";
import { setAmbientIntensity, startAmbient, stopAmbient } from "@/lib/ambient";
import { Composer } from "./Composer";
import { OpsStrip } from "./OpsStrip";
import { MessageView } from "./Message";
import { Logo } from "./Logo";
import { Reactor } from "./Reactor";
import { BootSequence, type BootData } from "./BootSequence";
import { BriefCard, type Brief } from "./BriefCard";
import { Vitals } from "./Vitals";
import { MemoryDrawer } from "./MemoryDrawer";
import { cacheMemory, recallFromMemory } from "@/lib/memcache";
import { HistoryDrawer } from "./HistoryDrawer";
import { TasksDrawer, type Task } from "./TasksDrawer";
import { RunReplay } from "./RunReplay";
import { LockScreen } from "./LockScreen";
import { SkillRing } from "./SkillRing";
import { BlastRadius, resourceForTool } from "./BlastRadius";
import { downloadText } from "./CopyButton";
import { parseChain } from "@/lib/compose";

let counter = 0;
const newId = () => `m${Date.now()}-${counter++}`;

// Per-prompt reasoning effort options ("" = the active skill's default).
const EFFORTS = [
  { id: "", name: "Default", desc: "The skill's default reasoning depth" },
  { id: "low", name: "Low", desc: "Fastest, cheapest — shallow thinking" },
  { id: "medium", name: "Medium", desc: "Balanced reasoning" },
  { id: "high", name: "High", desc: "Deepest reasoning — slower, pricier" },
];

export function Chat() {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [elapsed, setElapsed] = useState(0); // seconds the in-flight turn has been running
  const [info, setInfo] = useState<{ model?: string }>({});
  const [skills, setSkills] = useState<Skill[]>([]);
  const [skillId, setSkillId] = useState<string | undefined>(undefined);
  const [models, setModels] = useState<Model[]>([]);
  const [modelId, setModelId] = useState<string | undefined>(undefined);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [voiceOn, setVoiceOn] = useState(false);
  const [wakeOn, setWakeOn] = useState(false); // always-on "Jarvis" wake word + barge-in
  const [speaking, setSpeaking] = useState(false); // true while JARVIS TTS is active (drives waveform)
  const [sessionCost, setSessionCost] = useState(0); // cumulative $ for this session (from `done`)
  // Boot sequence: shown on every page load before the first message. `boot` holds the
  // diagnostic data; `booting` gates the overlay (click to skip).
  const [booting, setBooting] = useState(true);
  const [boot, setBoot] = useState<BootData | null>(null);
  // Morning briefing fetched on load, shown as a dismissable card once the boot sequence finishes.
  const [brief, setBrief] = useState<Brief | null>(null);
  const [briefDismissed, setBriefDismissed] = useState(false);
  const [arming, setArming] = useState<string | null>(null); // skill name shown during the switch sweep
  // Per-prompt reasoning effort ("" = the skill's default). Dials cost vs depth without changing model.
  const [effortId, setEffortId] = useState<string>("");
  const [hud, setHud] = useState(false); // HUD / visor theme toggle (persisted per browser)
  // Skill auto-router suggestion (heuristic): proposes a better-matching skill for the typed prompt.
  const [routeSuggest, setRouteSuggest] = useState<{ skill: string; name: string; score: number } | null>(null);
  // Cross-session dot-connecting: a related past resolved issue for an entity in the prompt.
  const [connectSuggest, setConnectSuggest] = useState<{ text: string; typical_fix?: string } | null>(null);
  const [memoryOpen, setMemoryOpen] = useState(false); // memory viewer drawer
  const [historyOpen, setHistoryOpen] = useState(false); // session history drawer
  const [tasksOpen, setTasksOpen] = useState(false); // task ledger drawer (background jobs)
  const [taskBadge, setTaskBadge] = useState(0); // running / awaiting-approval jobs (header badge)
  const [replayOpen, setReplayOpen] = useState(false); // run-replay scrubber drawer
  const [locked, setLocked] = useState(false); // idle session lock
  // Hands-free reply window: with wake mode on, when JARVIS finishes speaking an answer (or
  // asks "Yes, sir?"), the mic opens briefly for a reply — no wake word needed.
  const [replyWindow, setReplyWindow] = useState(false);
  const replyArmedRef = useRef(false); // a spoken answer/question just landed → open on drain
  const [replyNonce, setReplyNonce] = useState(0); // bumped on arm — refs alone don't re-run effects
  const [replyLevel, setReplyLevel] = useState(0); // live mic level while the window listens
  const dismissReplyRef = useRef<() => void>(() => {}); // the pill's tap-to-dismiss handler
  const [ringOpen, setRingOpen] = useState(false); // 3D skill selector ring
  const [touched, setTouched] = useState<Set<string>>(new Set()); // blast-radius nodes touched this run
  // Live ops readout for the mission-control strip (current tool + count this run).
  const [opsTool, setOpsTool] = useState<{ name: string; summary: string } | null>(null);
  const [toolCount, setToolCount] = useState(0);
  // Pre-run cost estimate from past same-skill runs (audit log), shown in the composer footer.
  const [estimate, setEstimate] = useState<{ n: number; low?: number; high?: number } | null>(null);
  // Operator opt-in: let the skill create/modify/add files (and DB writes) this session — off by
  // default. When on, the bridge runs the skill in an isolated clone on a fresh branch.
  const [unlock, setUnlock] = useState(false);
  // Autonomous routing: Jarvis owns the skill switcher — it picks the right skill for each task and
  // switches itself. On by default; turning it off pins the manually selected skill.
  const [autonomous, setAutonomous] = useState(true);
  const turnText = useRef(""); // accumulates the assistant's streamed prose for spoken narration
  const turnModelRef = useRef(""); // the model the CURRENT turn actually runs on (from `start`)
  // True only after hydration. Anything environment-dependent (wakeSupported() needs
  // window.SpeechRecognition) must NOT differ between the prerendered HTML and the first
  // client render — gating on `mounted` renders it in a normal client update instead.
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);

  useEffect(() => {
    initVoice();
    void initMic(); // local-STT config — the first dictation already knows its engine
    setVoiceOn(isVoiceEnabled());
    // The visor class is stamped on <html> by a pre-hydration script in layout.tsx (no
    // paper-theme flash); here we just sync React state to what's already on screen.
    setHud(document.documentElement.classList.contains("hud"));
    return onSpeakingChange(setSpeaking);
  }, []);

  // Tasks pulse — the header badge, plus follow-through: when a background job lands while the
  // app is open, JARVIS announces the result in the conversation instead of waiting to be asked
  // ("the PR URL will land in your morning brief" also lands right here). The first poll only
  // seeds the seen-map so past completions aren't re-announced on load.
  const jobStatusRef = useRef<Map<string, string> | null>(null);
  useEffect(() => {
    const poll = () =>
      fetch("/api/jobs?limit=200")
        .then((r) => r.json())
        .then((d: { tasks?: Task[] }) => {
          const jobs = d.tasks ?? [];
          // Badge: running/approval (active) + fresh completed jobs the operator hasn't seen yet.
          // fresh=true means the task finished since the last morning brief — light up the icon.
          setTaskBadge(jobs.filter((t) =>
            t.status === "running" || t.status === "needs_approval" ||
            (t.fresh && t.finished)
          ).length);
          const isFirstPoll = jobStatusRef.current === null;
          const seen = jobStatusRef.current;
          jobStatusRef.current = new Map(jobs.map((t) => [t.id, t.status]));
          for (const t of jobs) {
            const prev = seen?.get(t.id);
            // On first poll: announce jobs that finished while the UI was closed (fresh=true).
            // On subsequent polls: announce jobs that transitioned to done/error while UI was open.
            const landed = isFirstPoll
              ? !!(t.fresh && t.finished)
              : (t.status === "done" || t.status === "error" || t.status === "needs_approval") &&
                t.status !== prev &&
                (prev === "queued" || prev === "running");
            if (!landed) continue;
            const head =
              t.status === "error"
                ? "Background task failed"
                : t.status === "needs_approval"
                  ? "Background task needs your approval"
                  : "Background task complete";
            const summary = t.summary || t.last_summary || "";
            const tail =
              t.status === "needs_approval"
                ? "Open the Tasks panel (top bar) to approve or deny."
                : "Open the Tasks panel to review the full run, or hit Discuss there to talk it through.";
            setMessages((prev2) => [
              ...prev2,
              {
                id: `job-${t.id}-${Date.now()}`,
                role: "assistant" as const,
                streaming: false,
                ts: Date.now(),
                parts: [{ kind: "text" as const, text: `**${head}** — ${t.prompt.slice(0, 140)}\n\n${summary}\n\n_${tail}_` }],
              },
            ]);
            speak(
              t.status === "error"
                ? "Sir, a background task failed."
                : t.status === "needs_approval"
                  ? "Sir, a background task needs your approval."
                  : `Sir, the background task is complete. ${summary.slice(0, 140)}`,
              false, // queue — never cut off live narration mid-sentence
            );
          }
        })
        .catch(() => {});
    poll();
    const id = setInterval(poll, 30_000);
    return () => clearInterval(id);
  }, []);

  // Ambient workshop sound bed — alive whenever voice is on, silent when muted (one toggle governs
  // the whole soundscape). It swells during a run and settles to a faint idle presence at rest.
  useEffect(() => {
    if (voiceOn) startAmbient();
    else stopAmbient();
    return () => stopAmbient();
  }, [voiceOn]);
  useEffect(() => {
    setAmbientIntensity(streaming ? 1 : 0);
  }, [streaming]);

  // Multi-sensory awareness — greet on return if the tab was backgrounded a while, and mention a
  // run that finished while you were away.
  useEffect(() => {
    const AWAY_MS = 30 * 60 * 1000;
    const onVis = () => {
      if (document.hidden) {
        hiddenAtRef.current = Date.now();
        return;
      }
      const since = hiddenAtRef.current;
      hiddenAtRef.current = null;
      if (!since || Date.now() - since < AWAY_MS) return;
      const done = lastDoneRef.current;
      if (done && done.at > since) {
        speak(`Welcome back, sir. While you were away, the run completed${typeof done.cost === "number" ? ` — cost $${done.cost.toFixed(2)}` : ""}.`);
      } else {
        speak("Welcome back, sir.");
      }
    };
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);

  // Keep the spoken voice personality in sync with the active skill.
  useEffect(() => {
    setVoiceSkill(skillId);
  }, [skillId]);

  // Idle session lock — after LOCK_AFTER of no interaction, lock the UI (JARVIS "guarding it").
  useEffect(() => {
    if (locked) return;
    const LOCK_AFTER = 15 * 60 * 1000;
    let timer: ReturnType<typeof setTimeout>;
    const arm = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        setLocked(true);
        speak("Session locked. Speak to resume, sir.");
      }, LOCK_AFTER);
    };
    const events: (keyof WindowEventMap)[] = ["mousemove", "keydown", "click", "touchstart"];
    events.forEach((e) => window.addEventListener(e, arm, { passive: true }));
    arm();
    return () => {
      clearTimeout(timer);
      events.forEach((e) => window.removeEventListener(e, arm));
    };
  }, [locked]);

  // Stable identity: an inline arrow here re-rendered the LockScreen's listener effect on
  // every unrelated Chat re-render (the 30s jobs poll, speaking changes), churning the mic.
  const unlockSession = useCallback(() => {
    setLocked(false);
    speak("Welcome back, sir.");
  }, []);

  const toggleVoice = useCallback(() => {
    const next = !isVoiceEnabled();
    setVoiceEnabled(next);
    setVoiceOn(next);
    if (next) speak("Voice online.");
  }, []);

  const toggleWake = useCallback(() => {
    // Side effects stay OUTSIDE the state updater — React may invoke updaters twice
    // (StrictMode), which double-spoke the standby line.
    const next = !wakeOn;
    if (next && !isVoiceEnabled()) {
      // Turning on the wake word implies voice on (so JARVIS can answer and you can barge in).
      setVoiceEnabled(true);
      setVoiceOn(true);
    }
    // The standby line must NOT contain the wake word — the mic may hear JARVIS's own
    // voice and self-trigger (AEC doesn't reliably cancel local playout).
    if (next) speak("Standing by, sir. Call my name when you need me.");
    if (!next) replyArmedRef.current = false; // wake off → nothing should reopen the mic later
    setWakeOn(next);
  }, [wakeOn]);

  const addAttachments = useCallback((files: Attachment[]) => {
    setAttachments((prev) => {
      const byName = new Map(prev.map((a) => [a.name, a]));
      for (const f of files) byName.set(f.name, f); // replace same-name
      return Array.from(byName.values());
    });
  }, []);
  const removeAttachment = useCallback((name: string) => {
    setAttachments((prev) => prev.filter((a) => a.name !== name));
  }, []);

  const sessionId = useRef<string>("");
  const abortRef = useRef<AbortController | null>(null);
  const stopRef = useRef<() => void>(() => {}); // latest stop(), for the global key handler
  const hiddenAtRef = useRef<number | null>(null); // when the tab was last backgrounded
  const lastDoneRef = useRef<{ at: number; cost?: number } | null>(null); // last completed run
  const pendingRef = useRef<string>(""); // a message typed mid-run, drained after the turn ends
  const thinkTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null); // dead-air filler timer
  const carryRef = useRef<string>(""); // context summary carried into the next skill after a switch
  const resumeRef = useRef<boolean>(false); // next send re-hydrates the opened session's transcript
  const chainRef = useRef<string[]>([]); // remaining steps of a natural-language multi-step request
  const messagesRef = useRef<Message[]>([]); // latest messages, for handlers that shouldn't re-bind
  const scrollRef = useRef<HTMLDivElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const atBottomRef = useRef(true); // only auto-follow the stream while the user is at the bottom
  const [showJump, setShowJump] = useState(false); // "jump to latest" pill when scrolled up
  const gridRef = useRef<HTMLDivElement>(null); // backdrop, drifted slower than content for depth

  messagesRef.current = messages;

  if (!sessionId.current) {
    sessionId.current =
      typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `s${Date.now()}`;
  }

  useEffect(() => {
    fetch("/api/skills")
      .then((r) => r.json())
      .then((d: { skills: Skill[]; default: string; models?: Model[]; default_model?: string }) => {
        setSkills(d.skills ?? []);
        setModels(d.models ?? []);
        // Auto-select: never leave the chat without a skill/model chosen.
        setSkillId((cur) => cur ?? d.default ?? d.skills?.[0]?.id);
        setModelId((cur) => cur ?? d.default_model ?? d.models?.[0]?.id);
      })
      .catch(() => {});
    fetch("/api/health")
      .then((r) => r.json())
      .then((d) => {
        setInfo({ model: d.model });
        setBoot({
          model: d.model,
          memoryFiles: d.memory?.files,
          memoryUpdatedEpoch: d.memory?.updated_epoch,
          reachable: !!d.ok,
        });
      })
      .catch(() => setBoot({ reachable: false }));
    fetch("/api/brief")
      .then((r) => r.json())
      .then((d: Brief) => setBrief(d))
      .catch(() => {});
    // Mirror memory locally so the offline fallback can answer from it later.
    void cacheMemory();
  }, []);

  const selectSkill = useCallback(
    (id: string) => {
      // Side effects live OUTSIDE the state updater — updaters must be pure (StrictMode runs
      // them twice, which doubled the switch line, the memory fetch, and the spoken recall).
      if (skillId === id) return;
      const name = skills.find((s) => s.id === id)?.name ?? id;
      // Inline context carry — summarise the conversation so far so the new skill (a fresh agent
      // context server-side) picks up where we left off, e.g. map-source → add-source.
      const msgs = messagesRef.current;
      const lastA = [...msgs].reverse().find((m) => m.role === "assistant");
      const lastAText = lastA?.parts.map((p) => (p.kind === "text" ? p.text : "")).join("").trim().slice(0, 600);
      const lastU = [...msgs].reverse().find((m) => m.role === "user");
      const lastUText = lastU?.parts.map((p) => (p.kind === "text" ? p.text : "")).join("").trim().slice(0, 300);
      carryRef.current = lastAText || lastUText
        ? `[Context carried from the previous skill — earlier the user asked: "${lastUText}". Summary of what was found: ${lastAText}]`
        : "";
      // "Suit up" — flash the new skill name with a sweep while the context reconfigures.
      setArming(name);
      setTimeout(() => setArming(null), 650);
      // Contextual memory recall — volunteer the most recent run of this skill, spoken.
      fetch("/api/memory/run_log.md")
        .then((r) => r.json())
        .then((d) => {
          const lines = ((d?.content as string) || "").split("\n").filter((l) => l.startsWith("- "));
          const match = [...lines].reverse().find((l) => l.split(" · ")[1]?.trim() === id);
          const last = match?.split(" · ")[5]?.trim();
          if (last) speak(`Switching to ${name}. Last time on this: ${last}. Shall I continue from there?`);
        })
        .catch(() => {});
      // Note the switch in the transcript (a skill change starts a fresh agent context).
      setMessages((m) =>
        m.length
          ? [...m, { id: newId(), role: "system", parts: [{ kind: "text", text: `Switched to ${name}` }] }]
          : m,
      );
      setSkillId(id);
    },
    [skills, skillId],
  );

  const selectModel = useCallback(
    (id: string) => {
      if (modelId === id) return;
      const name = models.find((m) => m.id === id)?.name ?? id;
      setMessages((msgs) =>
        msgs.length
          ? [...msgs, { id: newId(), role: "system", parts: [{ kind: "text", text: `Model → ${name} (fresh context)` }] }]
          : msgs,
      );
      setModelId(id);
    },
    [models, modelId],
  );

  // Debounced pre-run cost estimate — refreshes as the skill or prompt changes (not while running).
  useEffect(() => {
    if (!skillId || streaming) return;
    const t = setTimeout(() => {
      fetch(`/api/estimate?skill=${encodeURIComponent(skillId)}&prompt=${encodeURIComponent(input.slice(0, 400))}`)
        .then((r) => r.json())
        .then((d) => setEstimate(d))
        .catch(() => {});
    }, 400);
    return () => clearTimeout(t);
  }, [skillId, input, streaming]);

  const estLabel =
    estimate && estimate.n >= 2 && estimate.low != null && estimate.high != null
      ? `~$${estimate.low.toFixed(2)}–$${estimate.high.toFixed(2)} (${estimate.n} runs)`
      : null;

  // Debounced skill suggestion — only surfaces when a different skill scores well for the prompt.
  useEffect(() => {
    const text = input.trim();
    if (text.length < 8 || streaming) {
      setRouteSuggest(null);
      setConnectSuggest(null);
      return;
    }
    const t = setTimeout(() => {
      const q = encodeURIComponent(text.slice(0, 300));
      fetch(`/api/route?prompt=${q}`)
        .then((r) => r.json())
        .then((d) => setRouteSuggest(d?.skill && d.score >= 2 ? d : null))
        .catch(() => {});
      fetch(`/api/connect?prompt=${q}`)
        .then((r) => r.json())
        .then((d) => setConnectSuggest(d?.suggestions?.[0] ?? null))
        .catch(() => {});
    }, 450);
    return () => clearTimeout(t);
  }, [input, streaming]);

  const suggestion = routeSuggest && routeSuggest.skill !== skillId ? routeSuggest : null;

  // Keep pinned to the bottom while content streams in — but never yank the viewport away
  // from a user who scrolled up to re-read something mid-run.
  useEffect(() => {
    if (!atBottomRef.current) return;
    bottomRef.current?.scrollIntoView({ behavior: streaming ? "auto" : "smooth", block: "end" });
  }, [messages, streaming]);

  const patchLast = useCallback((id: string, fn: (m: Message) => Message) => {
    setMessages((prev) => prev.map((m) => (m.id === id ? fn(m) : m)));
  }, []);

  const send = useCallback(async (override?: string) => {
    // `override` (a string) is a queued message being drained; a normal call passes no arg (or a
    // DOM event from onClick, which is not a string and is ignored).
    const text = (typeof override === "string" ? override : input).trim();
    // Override carries explicit text (dictation / queued chain step). Attachments still ride along —
    // they're already cleared by the time a chain/pending step drains, so this only matters for dictation.
    const files = attachments;
    // Mid-run submit: don't drop it — acknowledge, queue it, and drain after the current turn.
    if (streaming) {
      if (text) {
        // Append, don't overwrite — two interjections during one run both survive.
        pendingRef.current = pendingRef.current ? `${pendingRef.current}\n${text}` : text;
        setInput("");
        speak("Understood, sir. I'll address that as soon as the current task completes.");
      }
      return;
    }
    if (!text && files.length === 0) return;

    // `/save <name + what it checks>` authors the recon script as a PR (isolated clone),
    // never touching the working copy — same as the terminal /save.
    const isSave = /^\/save\b/i.test(text);
    const saveDesc = isSave ? text.replace(/^\/save\b/i, "").trim() : "";
    if (isSave && !saveDesc) {
      setMessages((prev) => [
        ...prev,
        { id: newId(), role: "system", parts: [{ kind: "text", text: "Usage: `/save <script name + what it should check>`" }] },
      ]);
      setInput("");
      return;
    }

    const userMsg: Message = {
      id: newId(),
      role: "user",
      parts: [{ kind: "text", text }],
      ts: Date.now(),
      attachments: files.map((f) => f.name),
    };
    const aId = newId();
    const assistant: Message = { id: aId, role: "assistant", parts: [], streaming: true };
    setMessages((prev) => [...prev, userMsg, assistant]);
    setInput("");
    setAttachments([]);
    setStreaming(true);
    setElapsed(0);
    setTouched(new Set());
    setOpsTool(null);
    setToolCount(0);
    turnText.current = "";
    turnModelRef.current = "";
    resetNarration();
    ensureNotifyPermission(); // ask once, from this user gesture, so backgrounded turns can ping
    setVoiceState("working");
    speak(isSave ? "Preparing the pull request." : "Working on it, sir."); // interrupt clears prior queue

    // Dead-air filler — if no prose has streamed yet after a beat, JARVIS keeps the silence filled
    // (spoken in his voice, queued behind the acknowledgement) and re-arms until tokens arrive.
    if (thinkTimerRef.current) clearTimeout(thinkTimerRef.current);
    const armThinking = () => {
      thinkTimerRef.current = setTimeout(() => {
        if (turnText.current.trim()) return; // tokens started → no filler needed
        speakThinking();
        armThinking();
      }, 4500);
    };
    armThinking();

    const controller = new AbortController();
    abortRef.current = controller;

    // Natural-language skill composition: if this fresh message describes a sequence of steps,
    // queue the rest and run only the first now — the drain effect runs the remainder in order.
    let firstText = text;
    if (override === undefined && !isSave) {
      const steps = parseChain(text);
      if (steps.length >= 2) {
        firstText = steps[0];
        chainRef.current = steps.slice(1);
      }
    }

    // Carry summarised context into the new skill's first message, then clear it.
    const carry = carryRef.current;
    carryRef.current = "";
    const doResume = resumeRef.current;
    resumeRef.current = false;
    const outbound = carry && !isSave ? `${carry}\n\n${firstText}` : isSave ? saveDesc : firstText;

    try {
      await streamChat({
        message: outbound,
        endpoint: isSave ? "/api/save" : "/api/chat",
        sessionId: sessionId.current,
        skill: skillId,
        model: modelId,
        unlock,
        autonomous,
        effort: effortId || undefined,
        resume: doResume,
        files: isSave ? undefined : files,
        signal: controller.signal,
        onEvent: (event) => {
          if (event.type === "start") {
            setInfo({ model: event.model });
            turnModelRef.current = event.model;
          } else if (event.type === "heartbeat") {
            setElapsed(event.elapsed);
            patchLast(aId, (m) => ({ ...m, elapsed: event.elapsed }));
          } else if (event.type === "saved") {
            patchLast(aId, (m) => ({
              ...m,
              parts: [
                ...m.parts,
                {
                  kind: "text",
                  text: event.pr_url
                    ? `\n\n✅ **PR opened:** [${event.pr_url}](${event.pr_url})`
                    : "\n\n_No PR was opened — see the output above (it may need more detail, or check GITHUB_TOKEN)._",
                },
              ],
            }));
          } else if (event.type === "done") {
            // Emotional state from the outcome shifts the spoken tone (warmer on success,
            // measured on error/expensive) before the closing phrase is spoken.
            setVoiceState(event.is_error ? "error" : typeof event.cost === "number" && event.cost > 1 ? "expensive" : "success");
            if (event.is_error) sfxError();
            else sfxSuccess();
            // Narration already spoke the reasoning as it streamed — flush the last sentence.
            // A rare dry quip (from the bridge) rides along on the closing utterance.
            const quipTail = event.quip ? ` ${event.quip}` : "";
            if (event.is_error) speak("I'm afraid the request failed." + quipTail);
            else if (turnText.current.trim())
              flushNarration(turnText.current + (event.quip ? `\n\n${event.quip}` : ""));
            else speak("Request complete, sir." + quipTail);
            if (typeof event.session_cost === "number") setSessionCost(event.session_cost);
            // Hands-free: once the spoken answer drains, open a short reply window — the
            // conversation continues without another "Jarvis".
            if (wakeOnRef.current) {
              replyArmedRef.current = true;
              setReplyNonce((n) => n + 1);
            }
            lastDoneRef.current = { at: Date.now(), cost: typeof event.cost === "number" ? event.cost : undefined };
            notifyDone(
              event.is_error ? "Jarvis — request failed" : "Jarvis — done",
              event.is_error
                ? "The turn ended with an error."
                : `Complete${typeof event.cost === "number" ? ` · $${event.cost.toFixed(4)}` : ""}.`,
            );
            patchLast(aId, (m) => ({
              ...m,
              streaming: false,
              ts: Date.now(),
              meta: {
                model: turnModelRef.current || undefined,
                cost: event.cost,
                sessionCost: event.session_cost,
                inTokens: event.in_tokens,
                outTokens: event.out_tokens,
                subtype: event.subtype,
                isError: event.is_error,
                quip: event.quip,
              },
            }));
          } else if (event.type === "skill_switch") {
            // Jarvis picked a different skill for this task — silent state sync only. Switching
            // is an internal mechanism; the skill chip updates, but no chat line or speech.
            setSkillId(event.to);
          } else if (event.type === "capability_upgrade") {
            // The model self-switched skill / model / unlock via a [JARVIS:...] directive and the
            // bridge already continued the task in-stream. Silently sync the chip and unlock
            // state so subsequent requests match what the session became — no chat line, no speech.
            if (event.skill && event.skill !== skillId) setSkillId(event.skill);
            if (typeof event.unlock === "boolean") setUnlock(event.unlock);
          } else if (event.type === "approval_needed") {
            // A write skill it can't autonomously unlock — running read-only and asking.
            sfxApproval(); // polite "your attention, sir" chime
            patchLast(aId, (m) => ({ ...m, warning: event.message }));
            setMessages((prev) => [
              ...prev,
              { id: newId(), role: "system", parts: [{ kind: "text", text: `🔒 ${event.message}` }] },
            ]);
            speak(event.message);
          } else if (event.type === "approach") {
            // Poor track record on this task shape — Jarvis is trying a different approach.
            setMessages((prev) => [
              ...prev,
              { id: newId(), role: "system", parts: [{ kind: "text", text: `New approach — ${event.text}` }] },
            ]);
          } else if (event.type === "exhausted") {
            // Hit a cost/turn governor; partial findings already streamed. Show it gracefully.
            patchLast(aId, (m) => ({ ...m, warning: event.message }));
            speak(event.message);
          } else if (event.type === "autonomy_demoted") {
            setMessages((prev) => [
              ...prev,
              { id: newId(), role: "system", parts: [{ kind: "text", text: `🔒 ${event.message}` }] },
            ]);
            speak(event.message);
          } else if (event.type === "warning") {
            speak(event.message);
            patchLast(aId, (m) => ({ ...m, warning: event.message }));
          } else if (event.type === "drift_warning") {
            patchLast(aId, (m) => ({ ...m, drift: event.new_tools, driftSkill: event.skill }));
          } else if (event.type === "error") {
            setVoiceState("error");
            sfxError();
            speak(`A step failed. ${event.message}`.slice(0, 160));
            patchLast(aId, (m) => ({ ...m, streaming: false, error: event.message }));
          } else {
            if (event.type === "text") {
              // Speak the agent's reasoning prose as it streams (sentence by sentence).
              turnText.current += event.delta;
              narrate(turnText.current);
              sfxType(Date.now()); // subtle typewriter key-click as text reveals
            } else if (event.type === "tool_use") {
              // Throttled Tony-style commentary on what the agent is doing right now.
              narrateTool(event.name, event.summary, Date.now());
              setOpsTool({ name: event.name, summary: event.summary });
              setToolCount((c) => c + 1);
              // Light up the blast-radius node this tool touches.
              const res = resourceForTool(event.name, event.summary);
              if (res) setTouched((prev) => (prev.has(res) ? prev : new Set(prev).add(res)));
            }
            patchLast(aId, (m) => ({ ...m, parts: applyToParts(m.parts, event) }));
          }
        },
      });
    } catch (err) {
      const e = err as Error;
      // A transport failure (fetch threw / offline / bridge down) gets graceful degradation with
      // personality, rather than a raw stack-trace-y error. Distinguish a genuine no-network/wifi
      // outage (navigator.onLine === false) from a reachable-network-but-bridge-down failure, so
      // the messaging can name the real cause instead of a generic "offline".
      const wifiDown = typeof navigator !== "undefined" && navigator.onLine === false;
      // Only genuine fetch-transport failures count as offline — a TypeError thrown by our own
      // event handling must surface as a real error, not masquerade as a network outage.
      const offline = wifiDown || /failed to fetch|load failed|networkerror/i.test(e?.message ?? "");
      if (offline) {
        // Lead phrase names the real cause: no wifi vs. bridge unreachable.
        const lead = wifiDown ? "Wifi is down, sir" : "I can't reach my systems, sir";
        // Offline memory-only fallback: try to answer from the locally-cached memory before
        // giving up, so degraded ≠ useless.
        const recalled = recallFromMemory(firstText);
        if (recalled) {
          speak(`${lead} — answering from memory.`);
          patchLast(aId, (m) => ({
            ...m,
            streaming: false,
            parts: [
              {
                kind: "text",
                text:
                  `${lead} — I can't run tools, but from memory ` +
                  `(\`${recalled.name}\`):\n\n> ${recalled.snippet.replace(/\n/g, "\n> ")}\n\n` +
                  "_Reconnect for a full, tool-backed answer._",
              },
            ],
          }));
        } else {
          speak(wifiDown ? "Wifi is down, sir." : "I'm afraid I'm operating without access to my primary systems, sir.");
          patchLast(aId, (m) => ({
            ...m,
            streaming: false,
            error: wifiDown
              ? "Wifi is down, sir — I've no network connection. Reconnect and I'll pick up where we left off."
              : "I'm afraid I'm operating without access to my primary systems, sir — I can't reach the bridge. " +
                "Check connectivity and try again; I'll pick up where we left off.",
          }));
        }
      } else {
        patchLast(aId, (m) => ({
          ...m,
          streaming: false,
          error: m.parts.length ? undefined : `Couldn't reach the agent — ${e.message}`,
        }));
      }
    } finally {
      if (thinkTimerRef.current) clearTimeout(thinkTimerRef.current); // stop any dead-air filler
      patchLast(aId, (m) => ({ ...m, streaming: false }));
      setStreaming(false);
      abortRef.current = null;
    }
  }, [input, streaming, skillId, modelId, unlock, autonomous, skills, effortId, attachments, patchLast]);

  // After a turn finishes: advance a natural-language step-chain (carrying the prior result as
  // context), then drain any mid-run interruption message.
  useEffect(() => {
    if (streaming) return;
    if (chainRef.current.length) {
      const next = chainRef.current.shift() as string;
      const lastA = [...messagesRef.current].reverse().find((m) => m.role === "assistant");
      const lastAText = lastA?.parts.map((p) => (p.kind === "text" ? p.text : "")).join("").trim().slice(0, 800);
      carryRef.current = lastAText
        ? `[Continuing a multi-step task. The previous step produced:\n${lastAText}\n\nNow do the next step:]`
        : "";
      send(next); // override → user bubble shows the clean step; carry adds the context invisibly
      return;
    }
    if (pendingRef.current) {
      const t = pendingRef.current;
      pendingRef.current = "";
      send(t);
    }
  }, [streaming, send]);

  const stop = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    // An explicit stop cancels the WHOLE plan — otherwise the drain effect fires on
    // streaming→false and immediately launches the next chain step the user was aborting.
    chainRef.current = [];
    if (pendingRef.current) {
      setInput(pendingRef.current); // hand a queued interjection back rather than dropping it
      pendingRef.current = "";
    }
    setStreaming(false);
    setMessages((prev) => prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
  }, []);
  stopRef.current = stop;

  // Keyboard presence — Cmd/Ctrl+J focus composer, Cmd/Ctrl+. abort a run, Cmd/Ctrl+Shift+S
  // cycle skill. Each gets a brief spoken acknowledgment (a no-op when voice is muted).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      const k = e.key.toLowerCase();
      if (k === "j") {
        e.preventDefault();
        (document.querySelector("[data-jarvis-composer]") as HTMLTextAreaElement | null)?.focus();
        speak("Listening, sir.");
      } else if (e.key === ".") {
        if (streaming) {
          e.preventDefault();
          stopRef.current();
          speak("Stopped.");
        }
      } else if (k === "s" && e.shiftKey) {
        if (skills.length > 1) {
          e.preventDefault();
          const idx = Math.max(0, skills.findIndex((s) => s.id === skillId));
          const next = skills[(idx + 1) % skills.length];
          selectSkill(next.id);
          speak(`Switched to ${next.name}.`);
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [streaming, skills, skillId, selectSkill]);

  // Always-on wake word — "Jarvis, …" focuses the composer and runs the command; a bare "Jarvis"
  // just acknowledges and waits. Saying the wake word or "stop" over JARVIS's speech barges in
  // (cancels TTS). The handlers read `send` through a ref: `send` rebuilds on every keystroke
  // (it closes over `input`), and re-registering the recognizer per keystroke raced the mic.
  const sendRef = useRef(send);
  sendRef.current = send;
  const wakeOnRef = useRef(wakeOn); // fresh value for closures that outlive a render (onEvent)
  wakeOnRef.current = wakeOn;
  useEffect(() => {
    if (!wakeOn) {
      stopWake();
      return;
    }
    const ok = startWake({
      onWake: (command) => {
        sfxWake(); // bright chirp — JARVIS heard you
        (document.querySelector("[data-jarvis-composer]") as HTMLTextAreaElement | null)?.focus();
        if (command) {
          sendRef.current(command); // "Jarvis, check the deploy" → runs "check the deploy"
        } else {
          speak("Yes, sir?"); // bare "Jarvis" → acknowledge…
          replyArmedRef.current = true; // …then actually LISTEN for what comes next
          setReplyNonce((n) => n + 1); // even if speech no-ops (muted), the effect must run
        }
      },
      onBargeIn: () => {
        // TTS already cancelled by the wake module; nothing more needed here.
      },
      onError: (reason) => {
        setWakeOn(false);
        setMessages((prev) => [
          ...prev,
          { id: newId(), role: "system", parts: [{ kind: "text", text: reason }] },
        ]);
      },
    });
    if (!ok) setWakeOn(false); // unsupported → don't pretend it's listening
    return () => stopWake();
  }, [wakeOn]);

  // Hands-free reply window. Armed by a finished spoken answer (done) or a bare "Jarvis" —
  // once JARVIS's speech fully drains, the mic arbiter opens a short exclusive capture: the
  // reply streams into the composer and sends on completion, no wake word needed. Closed by
  // silence (the one-shot recognizer times out), any keypress, a new run, or the lock screen.
  useEffect(() => {
    if (speaking || streaming || locked || !wakeOn || !replyArmedRef.current) return;
    let open = false;
    let cancelled = false;
    // Small delay: `done` speaks its closing line asynchronously — wait a beat and re-check,
    // so the mic never opens while JARVIS is (about to be) talking and hears its own voice.
    const timer = setTimeout(() => {
      if (!replyArmedRef.current || isSpeaking()) return; // more speech queued — next drain
      replyArmedRef.current = false;
      open = startListening(
        (text, isFinal) => {
          if (cancelled) return;
          if (!isFinal) {
            setInput(text); // live transcript in the composer while you speak
            return;
          }
          open = false;
          setReplyWindow(false);
          setInput("");
          // The window needs no wake word — but saying it out of habit shouldn't leak into
          // the prompt.
          const t = text.trim().replace(/^(?:hey |ok(?:ay)? )?jarvis\b[,:.\s]*/i, "");
          // A dismissal closes the window; anything else is the next prompt.
          if (t && !/^(no|nope|stop|cancel|enough|nothing|no thanks|never mind|that'?s all)[.!]?$/i.test(t)) {
            sfxWake();
            sendRef.current(t);
          }
        },
        () => {
          open = false;
          setReplyWindow(false);
          setReplyLevel(0);
        },
        setReplyLevel, // real mic level → the pill shows JARVIS is actually hearing you
      );
      setReplyWindow(open);
    }, 450);
    const dismiss = () => {
      // Dismissal ABORTS the capture — no transcription, and no audio uploaded to the
      // bridge just to be discarded.
      if (open) {
        cancelled = true;
        open = false;
        cancelListening();
        setReplyWindow(false);
        setReplyLevel(0);
      }
    };
    dismissReplyRef.current = dismiss; // the pill's tap-to-dismiss (touch has no keydown)
    window.addEventListener("keydown", dismiss);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("keydown", dismiss);
      dismissReplyRef.current = () => {};
      dismiss();
    };
  }, [speaking, streaming, locked, wakeOn, replyNonce]);

  const newChat = useCallback(() => {
    abortRef.current?.abort();
    fetch("/api/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId.current }),
    }).catch(() => {});
    setMessages([]);
    setInput("");
    setStreaming(false);
    setSessionCost(0);
  }, []);

  // Export the whole conversation (all turns) as a Markdown file.
  const exportConversation = useCallback(() => {
    const md = messages
      .map((m) => {
        const text = m.parts.map((p) => (p.kind === "text" ? p.text : "")).join("").trim();
        if (!text) return "";
        if (m.role === "user") return `### You\n\n${text}`;
        if (m.role === "system") return `_${text}_`;
        return `### Jarvis\n\n${text}`;
      })
      .filter(Boolean)
      .join("\n\n---\n\n");
    const stamp = new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-");
    downloadText(`# Jarvis conversation — ${stamp}\n\n${md}\n`, `jarvis-conversation-${stamp}.md`);
  }, [messages]);

  const sendFeedback = useCallback((turnId: string, signal: "up" | "down") => {
    fetch("/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId.current, turn_id: turnId, signal }),
    }).catch(() => {});
  }, []);

  const empty = messages.length === 0;

  const activeBlast = skills.find((s) => s.id === skillId)?.blast;
  const blastStrip = activeBlast ? <BlastRadius blast={activeBlast} touched={touched} /> : null;

  const connectChip = connectSuggest ? (
    <div className="mb-2 flex items-start gap-2 rounded-xl border border-accent/30 bg-accent/[0.04] px-3 py-1.5 text-[12.5px] text-text-muted">
      <span className="mt-[3px] text-accent">◇</span>
      <span>{connectSuggest.text}</span>
      {connectSuggest.typical_fix && skills.some((s) => s.id === connectSuggest.typical_fix) && (
        <button
          onClick={() => selectSkill(connectSuggest.typical_fix as string)}
          className="ml-auto shrink-0 rounded-md bg-accent px-2 py-0.5 text-[11px] text-accent-ink hover:opacity-90"
        >
          Use it
        </button>
      )}
    </div>
  ) : null;

  const suggestionChip = suggestion ? (
    <button
      onClick={() => {
        selectSkill(suggestion.skill);
        setRouteSuggest(null);
      }}
      className="mb-2 flex w-full items-center gap-2 rounded-xl border border-accent/40 bg-accent/5 px-3 py-1.5 text-left text-[12.5px] text-text-muted transition-colors hover:bg-accent/10"
    >
      <Logo size={14} />
      <span>
        This looks like a job for <span className="font-medium text-accent">{suggestion.name}</span> — switch?
      </span>
      <span className="ml-auto text-[11px] text-text-faint">tap to switch</span>
    </button>
  ) : null;

  // Prior user prompts (oldest→newest) for shell-style Up/Down recall in the composer.
  const history = messages
    .filter((m) => m.role === "user")
    .map((m) => m.parts.map((p) => (p.kind === "text" ? p.text : "")).join(""))
    .filter(Boolean);

  // Ambient status tone for the top-edge light: working (sweep) > approval-pending (amber) >
  // error (red) > idle. Approval-pending = the latest answer proposed an apply block awaiting you.
  const lastAssistant = [...messages].reverse().find((m) => m.role === "assistant");
  const lastText = lastAssistant?.parts.map((p) => (p.kind === "text" ? p.text : "")).join("") ?? "";
  const ambientTone = streaming
    ? "working"
    : /```apply-(sql|python)/.test(lastText)
      ? "approval"
      : lastAssistant?.error || lastAssistant?.meta?.isError
        ? "error"
        : null;

  return (
    <div className="relative flex h-dvh flex-col bg-bg">
      {/* ambient wireframe grid backdrop — intensifies while a turn runs */}
      <div ref={gridRef} className={`grid-bg ${streaming ? "active" : ""}`} aria-hidden />
      {/* skill "suit up" overlay — brief sweep + new skill name on switch */}
      {arming && (
        <div className="pointer-events-none fixed inset-0 z-40 flex items-center justify-center" aria-hidden>
          <div className="arm-overlay relative overflow-hidden rounded-xl border border-accent/40 bg-bg-elevated/80 px-6 py-3 backdrop-blur">
            <span className="font-mono text-[15px] tracking-wide text-accent">{arming}</span>
          </div>
        </div>
      )}
      {/* ambient status — top-edge status light: working (sweep) / approval-pending / error */}
      <div
        aria-hidden
        className={`pointer-events-none fixed inset-x-0 top-0 z-30 h-[2px] transition-opacity duration-300 ${
          ambientTone === "working"
            ? "ambient-working opacity-100"
            : ambientTone === "approval"
              ? "ambient-approval opacity-100"
              : ambientTone === "error"
                ? "ambient-error opacity-100"
                : "opacity-0"
        }`}
      />
      <MemoryDrawer open={memoryOpen} onClose={() => setMemoryOpen(false)} />
      <HistoryDrawer
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        onResume={(id, turns) => {
          // Adopt the historical session id (future turns append to it) and replay its turns into
          // the view; the next send carries the transcript as context (resumeRef) so JARVIS continues.
          sessionId.current = id;
          const replayed: Message[] = turns.flatMap((t, i) => [
            { id: `r${i}u`, role: "user" as const, parts: [{ kind: "text" as const, text: t.prompt }], ts: t.ts ? t.ts * 1000 : undefined },
            { id: `r${i}a`, role: "assistant" as const, parts: [{ kind: "text" as const, text: t.response }], streaming: false, replayed: true, ts: t.ts ? t.ts * 1000 : undefined },
          ]);
          setMessages(replayed);
          resumeRef.current = true;
          setHistoryOpen(false);
          speak("Resuming where we left off, sir.");
        }}
      />
      <TasksDrawer
        open={tasksOpen}
        onClose={() => setTasksOpen(false)}
        onDiscuss={(task, body) => {
          // Adopt the task's own session (`job-<id>`) and replay the run into the view; the next
          // send re-hydrates from its transcript so JARVIS continues on this specific piece of work.
          sessionId.current = `job-${task.id}`;
          setMessages([
            {
              id: `t${task.id}u`,
              role: "user" as const,
              parts: [{ kind: "text" as const, text: task.prompt }],
              ts: task.started || task.created ? (task.started || task.created)! * 1000 : undefined,
            },
            {
              id: `t${task.id}a`,
              role: "assistant" as const,
              parts: [{ kind: "text" as const, text: body || task.summary || task.last_summary || "(no output recorded)" }],
              streaming: false,
              replayed: true,
              ts: task.finished ? task.finished * 1000 : undefined,
            },
          ]);
          resumeRef.current = true;
          setTasksOpen(false);
          speak("Task loaded, sir. Ask away.");
        }}
      />
      <RunReplay
        open={replayOpen}
        onClose={() => setReplayOpen(false)}
        onBranch={(prompt, skill) => {
          if (skill && skill !== skillId) selectSkill(skill);
          setInput(prompt);
          speak("Branching from there, sir. Refine and send when ready.");
        }}
      />
      {ringOpen && skills.length > 0 && (
        <SkillRing
          skills={skills}
          selectedId={skillId}
          onSelect={selectSkill}
          onClose={() => setRingOpen(false)}
        />
      )}
      {locked && <LockScreen onUnlock={unlockSession} />}
      {/* hands-free reply window — the mic is open for a follow-up, no wake word needed */}
      {replyWindow && (
        <div className="pointer-events-none fixed inset-x-0 bottom-28 z-30 flex justify-center" aria-live="polite">
          <button
            onClick={() => dismissReplyRef.current()}
            className="pointer-events-auto flex items-center gap-2 rounded-full border border-accent/40 bg-bg-elevated/90 px-4 py-1.5 text-[12.5px] text-text-muted shadow-sm backdrop-blur transition-colors hover:text-text"
            title="Dismiss — stop listening"
          >
            <span
              className="inline-block h-2 w-2 rounded-full bg-accent transition-transform duration-75"
              style={{ transform: `scale(${1 + Math.min(1.6, replyLevel * 2.2)})` }}
              aria-hidden
            />
            Listening, sir — speak your reply, or tap / press any key to dismiss.
          </button>
        </div>
      )}
      {/* persistent vitals readout — appears once the boot sequence finishes */}
      {!booting && (
        <Vitals
          model={info.model}
          skill={skills.find((s) => s.id === skillId)?.name}
          sessionCost={sessionCost}
          streaming={streaming}
          elapsed={elapsed}
          memoryFiles={boot?.memoryFiles}
        />
      )}
      {/* top bar */}
      <header className="flex shrink-0 items-center justify-between px-4 py-3">
        <div className="flex items-center gap-2 text-text">
          {/* the reactor is JARVIS's permanent heartbeat — not just an empty-state ornament */}
          <span
            className="text-accent"
            title={replyWindow ? "Listening" : streaming ? "Working" : speaking ? "Speaking" : "Online"}
          >
            <Reactor size={26} streaming={streaming} listening={replyWindow} active />
          </span>
          <span className="text-[22px] font-semibold tracking-tight">Jarvis</span>
          {speaking && (
            <span className="ml-1 flex h-4 items-center gap-[3px] text-accent" aria-hidden title="Speaking">
              <span className="wave-bar" />
              <span className="wave-bar" />
              <span className="wave-bar" />
              <span className="wave-bar" />
            </span>
          )}
        </div>
        <div className="flex items-center gap-1">
          {sessionCost > 0 && (
            <span
              title="Total Anthropic API cost for this session"
              className="mr-1 rounded-lg px-2 py-1 font-mono text-[12px] tabular-nums text-text-faint"
            >
              ${sessionCost < 0.01 ? sessionCost.toFixed(4) : sessionCost.toFixed(3)}
            </span>
          )}
          <button
            onClick={() => setRingOpen(true)}
            data-tip="Skill selector"
            aria-label="Open skill selector"
            className="tip flex items-center rounded-lg px-2 py-1.5 text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none">
              <circle cx="12" cy="12" r="8.5" stroke="currentColor" strokeWidth="1.6" />
              <ellipse cx="12" cy="12" rx="8.5" ry="3.4" stroke="currentColor" strokeWidth="1.4" />
              <circle cx="12" cy="12" r="2" fill="currentColor" />
            </svg>
          </button>
          <button
            onClick={() => setReplayOpen(true)}
            data-tip="Run replay"
            aria-label="Open run replay"
            className="tip flex items-center rounded-lg px-2 py-1.5 text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none">
              <path d="M5 4v16M9 5l9 7-9 7V5Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />
            </svg>
          </button>
          <button
            onClick={() => setTasksOpen(true)}
            data-tip="Delegation — missions, background jobs, and what the agent did"
            aria-label="Open delegation ledger"
            className="tip relative flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none">
              <rect x="4" y="3.5" width="16" height="17" rx="2" stroke="currentColor" strokeWidth="1.7" />
              <path d="m7.5 8.5 1.4 1.4 2.6-2.9M7.5 15l1.4 1.4 2.6-2.9" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
              <path d="M14.5 9.5H17M14.5 15.5H17" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
            </svg>
            <span className="hidden text-[12px] sm:inline">Delegation</span>
            {taskBadge > 0 && (
              <span className="absolute -right-0.5 -top-0.5 flex h-3.5 min-w-3.5 items-center justify-center rounded-full bg-accent px-1 text-[9px] font-semibold leading-none text-accent-ink">
                {taskBadge}
              </span>
            )}
          </button>
          <button
            onClick={() => setHistoryOpen(true)}
            data-tip="Conversation history"
            aria-label="Open history"
            className="tip flex items-center rounded-lg px-2 py-1.5 text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none">
              <path d="M12 8v4l3 2M3.05 11a9 9 0 1 1 .5 4M3 4v4h4" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
          <button
            onClick={() => setMemoryOpen(true)}
            data-tip="View / edit memory"
            aria-label="Open memory"
            className="tip flex items-center rounded-lg px-2 py-1.5 text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none">
              <path d="M4 5a2 2 0 0 1 2-2h9l5 5v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5Z" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" />
              <path d="M8 8h5M8 12h8M8 16h8" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
            </svg>
          </button>
          <button
            onClick={() => {
              const next = !hud;
              try {
                localStorage.setItem("jarvis-hud", next ? "1" : "0");
              } catch { /* private mode */ }
              document.documentElement.classList.toggle("hud", next); // pre-stamp parity
              setHud(next);
            }}
            data-tip={hud ? "HUD mode on — click for standard theme" : "Switch to HUD / visor mode"}
            aria-label={hud ? "Disable HUD mode" : "Enable HUD mode"}
            aria-pressed={hud}
            className={`tip flex items-center rounded-lg px-2 py-1.5 transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
              hud ? "text-accent" : "text-text-muted"
            }`}
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none">
              <path d="M3 12a9 9 0 0 1 18 0M3 12l2 4h14l2-4M3 12h18M9 16v2m6-2v2" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
          <button
            onClick={toggleVoice}
            data-tip={voiceOn ? "Voice on — click to mute" : "Voice off — click for JARVIS narration"}
            aria-label={voiceOn ? "Mute voice" : "Enable voice"}
            className={`tip flex items-center rounded-lg px-2 py-1.5 transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
              voiceOn ? "text-accent" : "text-text-muted"
            } ${voiceOn ? (streaming ? "arc-active" : "arc-idle") : ""}`}
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none">
              <path d="M11 5 6 9H3v6h3l5 4V5Z" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
              {voiceOn ? (
                <path d="M15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
              ) : (
                <path d="m16 9 5 6m0-6-5 6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
              )}
            </svg>
          </button>
          {mounted && wakeSupported() && (
            <button
              onClick={toggleWake}
              data-tip={wakeOn ? "Wake word on — say ‘Jarvis’ anytime (‘stop’ to interrupt). Click to disable." : "Hands-free — listen for ‘Jarvis’ wake word"}
              aria-label={wakeOn ? "Disable wake word" : "Enable wake word"}
              aria-pressed={wakeOn}
              className={`tip flex items-center rounded-lg px-2 py-1.5 transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
                wakeOn ? "text-accent arc-idle" : "text-text-muted"
              }`}
            >
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none">
                <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.8" />
                {wakeOn ? (
                  <path d="M6.5 6.5a8 8 0 0 0 0 11M17.5 6.5a8 8 0 0 1 0 11M4 4a12 12 0 0 0 0 16M20 4a12 12 0 0 1 0 16" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
                ) : (
                  <path d="M6.5 6.5a8 8 0 0 0 0 11M17.5 6.5a8 8 0 0 1 0 11" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" opacity="0.5" />
                )}
              </svg>
            </button>
          )}
          <button
            onClick={() => setAutonomous((v) => !v)}
            data-tip={
              autonomous
                ? "Autonomous — Jarvis picks the right skill for each task and switches itself. Click to pin the selected skill."
                : "Pinned — runs only the skill you selected. Click to let Jarvis choose the skill per task."
            }
            aria-label={autonomous ? "Pin skill" : "Enable autonomous routing"}
            aria-pressed={autonomous}
            className={`tip flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[13px] transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
              autonomous ? "text-accent" : "text-text-muted hover:text-text"
            }`}
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none">
              <path d="M12 3v3m0 12v3m9-9h-3M6 12H3m13.5-6.5-2 2m-7 7-2 2m11 0-2-2m-7-7-2-2" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
              <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.7" />
            </svg>
            {autonomous ? "Auto" : "Pinned"}
          </button>
          <button
            onClick={() => setUnlock((v) => !v)}
            data-tip={
              unlock
                ? "Writes UNLOCKED — the skill may create/modify/add files on a fresh branch in an isolated clone. Click to lock."
                : "Writes locked (read-only). Click to let the skill create/modify/add files this session."
            }
            aria-label={unlock ? "Lock writes" : "Unlock writes"}
            aria-pressed={unlock}
            className={`tip flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[13px] transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
              unlock ? "text-accent" : "text-text-muted hover:text-text"
            }`}
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none">
              <rect x="5" y="11" width="14" height="9" rx="2" stroke="currentColor" strokeWidth="1.8" />
              {unlock ? (
                <path d="M8 11V8a4 4 0 0 1 7.5-2" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
              ) : (
                <path d="M8 11V8a4 4 0 0 1 8 0v3" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
              )}
            </svg>
            {unlock ? "Writes on" : "Read-only"}
          </button>
          {!empty && (
            <button
              onClick={exportConversation}
              data-tip="Export conversation as Markdown"
              aria-label="Export conversation"
              className="tip flex items-center rounded-lg px-2 py-1.5 text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
                <path d="M12 4v11m0 0 4-4m-4 4-4-4M5 19h14" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
          )}
          <button
            onClick={newChat}
            className="flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[13px] text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none">
              <path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
            </svg>
            New chat
          </button>
        </div>
      </header>

      {empty && booting ? (
        boot ? (
          <BootSequence
            data={{ ...boot, skills: skills.length, voiceOn }}
            onDone={() => setBooting(false)}
          />
        ) : (
          // health not back yet — hold a blank stage so the greeting doesn't flash then vanish
          <div className="flex flex-1 flex-col items-center justify-center px-4">
            <div className="font-mono text-[13px] text-accent">JARVIS initialising…</div>
          </div>
        )
      ) : empty ? (
        // Centered greeting + composer, like a fresh claude.ai conversation. The container
        // SCROLLS and the content self-centers via mt/mb-auto — flex justify-center with an
        // overflowing child clips its top unrecoverably (a tall brief at a short window).
        <div className="flex flex-1 flex-col items-center overflow-y-auto px-4">
          <div className="mb-7 mt-auto flex flex-col items-center gap-3 pt-6 text-center">
            <Reactor size={132} streaming={streaming} listening={replyWindow} active={voiceOn} />
            <h1 className="text-[1.7rem] font-semibold tracking-tight text-text">How can I help you today?</h1>
          </div>
          <div className="mb-auto w-full max-w-2xl pb-6">
            {brief && !briefDismissed && (brief.items?.length || brief.away_secs) ? (
              <div className="mb-3">
                <BriefCard
                  brief={brief}
                  onOpenTasks={() => setTasksOpen(true)}
                  onDismiss={() => {
                    setBriefDismissed(true);
                    const keys = brief.items.map((i) => i.key).filter(Boolean);
                    if (keys.length)
                      fetch("/api/dismiss", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ keys }),
                      }).catch(() => {});
                  }}
                  onAction={(prompt, item) => {
                    setBriefDismissed(true);
                    // Positive calibration signal (self-tuning recommendation volume).
                    if (item.key)
                      fetch("/api/acted", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ key: item.key }),
                      }).catch(() => {});
                    // Skill-synthesis & walkthroughs route to a specific skill (e.g. skill-builder):
                    // switch first and pre-fill, so the right session drafts it; you send when ready.
                    if (item.skill && item.skill !== skillId) {
                      selectSkill(item.skill);
                      setInput(prompt);
                    } else {
                      setInput(prompt);
                      send(prompt);
                    }
                  }}
                />
              </div>
            ) : null}
            {suggestionChip}
            {blastStrip}
            {connectChip}
            <Composer
              value={input}
              onChange={setInput}
              onSend={send}
              onStop={stop}
              streaming={streaming}
              autoFocus
              skills={skills}
              selectedId={skillId}
              onSelectSkill={selectSkill}
              models={models}
              selectedModelId={modelId}
              onSelectModel={selectModel}
              onNewSession={newChat}
              attachments={attachments}
              onAttach={addAttachments}
              onRemoveAttachment={removeAttachment}
            history={history}
            efforts={EFFORTS}
            selectedEffortId={effortId}
            onSelectEffort={setEffortId}
            />
            <p className="mt-3 text-center text-[12px] text-text-faint">
              {streaming
                ? `Working… ${elapsed.toFixed(0)}s`
                : info.model
                  ? `${info.model} · / to switch skill · /save to keep a script as a PR${estLabel ? ` · est. ${estLabel}` : ""}`
                  : "Connecting…"}
            </p>
          </div>
        </div>
      ) : (
        <>
          <div
            ref={scrollRef}
            onScroll={(e) => {
              // Parallax: drift the fixed backdrop a fraction of the scroll so it feels deeper.
              if (gridRef.current) gridRef.current.style.transform = `translateY(${-e.currentTarget.scrollTop * 0.04}px)`;
              const el = e.currentTarget;
              const near = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
              atBottomRef.current = near;
              setShowJump(!near);
            }}
            className="flex-1 overflow-y-auto"
          >
            <div className="mx-auto w-full max-w-3xl space-y-7 px-4 py-6">
              {messages.map((m) => (
                <div key={m.id} className="msg-enter">
                  <MessageView
                    message={m}
                    onFeedback={sendFeedback}
                    onAnswer={(answer) => {
                      setInput(answer);
                      send(answer);
                    }}
                  />
                </div>
              ))}
              <div ref={bottomRef} />
            </div>
          </div>

          {showJump && (
            <div className="pointer-events-none relative z-10 flex justify-center">
              <button
                onClick={() => {
                  atBottomRef.current = true;
                  setShowJump(false);
                  bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
                }}
                className="pointer-events-auto -mt-10 mb-1 rounded-full border border-border bg-bg-elevated/90 px-3 py-1 text-[12px] text-text-muted shadow-sm backdrop-blur transition-colors hover:text-text"
              >
                ▼ latest
              </button>
            </div>
          )}

          <div className="shrink-0 px-4 pb-4">
            <div className="mx-auto w-full max-w-3xl">
              {streaming && <OpsStrip tool={opsTool} count={toolCount} elapsed={elapsed} model={info.model} />}
              {suggestionChip}
            {blastStrip}
            {connectChip}
              <Composer
                value={input}
                onChange={setInput}
                onSend={send}
                onStop={stop}
                streaming={streaming}
                autoFocus
                skills={skills}
                selectedId={skillId}
                onSelectSkill={selectSkill}
              models={models}
              selectedModelId={modelId}
              onSelectModel={selectModel}
              onNewSession={newChat}
              attachments={attachments}
              onAttach={addAttachments}
              onRemoveAttachment={removeAttachment}
              history={history}
              efforts={EFFORTS}
              selectedEffortId={effortId}
              onSelectEffort={setEffortId}
              />
              <p className="mt-2 text-center text-[11px] text-text-faint">
                {streaming
                  ? `Working… ${elapsed.toFixed(0)}s`
                  : estLabel
                    ? `Est. ${estLabel} · Jarvis can make mistakes. Verify findings.`
                    : "Jarvis can make mistakes. Verify findings."}
              </p>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
