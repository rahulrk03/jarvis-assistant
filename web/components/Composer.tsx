"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { Model, Skill } from "@/lib/types";
import type { Attachment } from "@/lib/stream";
import { startMicAnalyser } from "@/lib/analyser";
import { speechSupported, startListening, stopListening } from "@/lib/mic";
import { WaveBars } from "./WaveBars";

export type Effort = { id: string; name: string; desc: string };

type Cmd = {
  key: string;
  kind: "session" | "model" | "skill" | "effort";
  name: string;
  hint: string;
  match: string;
  selected?: boolean;
  posture?: string; // blast-radius badge for skills (read-only / gated write / opens PRs)
  run: () => void;
};

// Classify a skill's blast radius from its mode + description so the palette can show a posture
// badge — the "capability card" cue for picking the right skill and setting expectations.
function skillPosture(s: Skill): string {
  const d = s.desc.toLowerCase();
  if (/\bpr\b|pull request|open a pr|scaffold/.test(d)) return "Opens PRs";
  if (/read-only|investigation|inspect|diagnose|audit/.test(d)) return "Read-only";
  if (s.mode === "propose") return "Gated write";
  return s.mode;
}

// Auto-growing input with a round send/stop button, skill + model pickers (bottom-left, like the
// claude.ai selectors), and a `/` command palette to switch skill/model or start a new session.
export function Composer({
  value,
  onChange,
  onSend,
  onStop,
  streaming,
  autoFocus,
  skills,
  selectedId,
  onSelectSkill,
  models,
  selectedModelId,
  onSelectModel,
  onNewSession,
  attachments,
  onAttach,
  onRemoveAttachment,
  history = [],
  efforts = [],
  selectedEffortId,
  onSelectEffort,
}: {
  value: string;
  onChange: (v: string) => void;
  onSend: (text?: string) => void; // optional text bypasses composer state (used by dictation)
  onStop: () => void;
  streaming: boolean;
  autoFocus?: boolean;
  skills: Skill[];
  selectedId?: string;
  onSelectSkill: (id: string) => void;
  models: Model[];
  selectedModelId?: string;
  onSelectModel: (id: string) => void;
  onNewSession: () => void;
  attachments: Attachment[];
  onAttach: (files: Attachment[]) => void;
  onRemoveAttachment: (name: string) => void;
  history?: string[]; // prior user prompts (oldest→newest) for Up/Down recall
  efforts?: Effort[];
  selectedEffortId?: string;
  onSelectEffort?: (id: string) => void;
}) {
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Text formats are sent as-is; everything else (PDF…) is sent base64 and decoded server-side.
  const TEXT_RE = /\.(json|md|markdown|txt|csv|tsv|sql|ya?ml|xml|log|html?|js|ts|jsx|tsx|py)$/i;

  async function readFile(f: File): Promise<Attachment> {
    const isText = TEXT_RE.test(f.name) || f.type.startsWith("text/") || f.type === "application/json";
    if (isText) return { name: f.name, content: await f.text(), encoding: "text" };
    const bytes = new Uint8Array(await f.arrayBuffer());
    let bin = "";
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return { name: f.name, content: btoa(bin), encoding: "base64" };
  }

  async function onPickFiles(e: React.ChangeEvent<HTMLInputElement>) {
    const picked = Array.from(e.target.files ?? []);
    const read = await Promise.all(picked.map(readFile));
    if (read.length) onAttach(read);
    e.target.value = ""; // allow re-picking the same file
  }
  const ref = useRef<HTMLTextAreaElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const [openMenu, setOpenMenu] = useState<null | "skill" | "model" | "effort">(null);
  const [active, setActive] = useState(0);
  // Shell-style prompt recall: histIdx === -1 means "live draft"; otherwise it indexes `history`.
  const [histIdx, setHistIdx] = useState(-1);
  const draftRef = useRef(""); // the in-progress text stashed when you start browsing history

  // Voice input (mic). While listening, interim transcript is appended to the text present when
  // the mic was tapped; a final result commits it and stops.
  const [listening, setListening] = useState(false);
  const [micError, setMicError] = useState<string | null>(null);
  const [micLevel, setMicLevel] = useState(0); // real mic amplitude (0..1) while dictating
  const micBaseRef = useRef("");
  const stopAnalyserRef = useRef<(() => void) | null>(null);
  // Generation counter: an analyser that resolves after its dictation session ended (stop
  // tapped before getUserMedia settled) must be closed, not adopted — else the mic stays open.
  const micSessionRef = useRef(0);
  const canMic = typeof window !== "undefined" && speechSupported();

  function stopAnalyser() {
    micSessionRef.current++;
    stopAnalyserRef.current?.();
    stopAnalyserRef.current = null;
    setMicLevel(0);
  }

  function toggleMic() {
    if (listening) {
      stopListening();
      stopAnalyser();
      setListening(false);
      return;
    }
    setMicError(null);
    micBaseRef.current = value ? value.trimEnd() + " " : "";
    const ok = startListening(
      (text, isFinal) => {
        const full = micBaseRef.current + text;
        onChange(full);
        if (isFinal) {
          stopListening();
          stopAnalyser();
          setListening(false);
          // Completed dictation submits the prompt directly (composer state hasn't flushed yet,
          // so pass the transcript to onSend rather than relying on `value`).
          if (full.trim()) onSend(full.trim());
          else ref.current?.focus();
        }
      },
      (err) => {
        setListening(false);
        stopAnalyser();
        if (err) setMicError(err);
      },
    );
    if (ok) {
      setListening(true);
      // Drive the waveform from the real mic signal (best-effort; no-op without permission).
      const session = ++micSessionRef.current;
      startMicAnalyser(setMicLevel).then((stop) => {
        if (micSessionRef.current === session) stopAnalyserRef.current = stop;
        else stop(); // listening already ended before the mic opened
      });
    } else {
      setMicError("Couldn't start voice input. Check microphone permission for this site in Chrome.");
    }
  }

  useEffect(
    () => () => {
      stopListening();
      stopAnalyserRef.current?.();
    },
    [],
  ); // stop the recognizer + analyser if unmounted mid-listen

  const selected = skills.find((s) => s.id === selectedId);
  const selectedModel = models.find((m) => m.id === selectedModelId);
  const selectedEffort = efforts.find((e) => e.id === (selectedEffortId ?? ""));

  // The full `/` command palette: new session, then models, then skills.
  const commands = useMemo<Cmd[]>(
    () => [
      { key: "new", kind: "session", name: "New session", hint: "Clear context and start fresh", match: "new reset clear session", run: onNewSession },
      ...models.map((m) => ({ key: m.id, kind: "model" as const, name: m.name, hint: m.desc, match: `${m.id} ${m.name} model`, selected: m.id === selectedModelId, run: () => onSelectModel(m.id) })),
      ...skills.map((s) => ({ key: s.id, kind: "skill" as const, name: s.name, hint: s.desc, match: `${s.id} ${s.name} skill`, selected: s.id === selectedId, posture: skillPosture(s), run: () => onSelectSkill(s.id) })),
      ...efforts.map((e) => ({ key: e.id || "default", kind: "effort" as const, name: e.name, hint: e.desc, match: `${e.id} ${e.name} effort reasoning`, selected: (selectedEffortId ?? "") === e.id, run: () => onSelectEffort?.(e.id) })),
    ],
    [skills, models, efforts, selectedId, selectedModelId, selectedEffortId, onSelectSkill, onSelectModel, onSelectEffort, onNewSession],
  );

  // `/foo` (no spaces yet) opens the palette, filtered by what's typed after the slash.
  const slash = /^\/([\w-]*)$/.exec(value);
  const slashQuery = slash ? slash[1].toLowerCase() : null;
  const filtered = slashQuery === null ? [] : commands.filter((c) => c.match.toLowerCase().includes(slashQuery));
  const slashOpen = slashQuery !== null && filtered.length > 0;

  const dropdownItems: Cmd[] = commands.filter((c) => c.kind === openMenu);
  const items = slashOpen ? filtered : openMenu ? dropdownItems : [];
  const menuOpen = items.length > 0;

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "0px";
    el.style.height = Math.min(el.scrollHeight, 240) + "px";
  }, [value]);

  useEffect(() => {
    if (autoFocus) ref.current?.focus();
  }, [autoFocus]);

  useEffect(() => setActive(0), [slashQuery, openMenu]);
  // When the input empties (sent, or fully deleted), stop browsing history.
  useEffect(() => {
    if (value === "") setHistIdx(-1);
  }, [value]);

  useEffect(() => {
    if (!openMenu) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpenMenu(null);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [openMenu]);

  const canSend = value.trim().length > 0 && !streaming;

  function run(c: Cmd) {
    c.run();
    if (slashOpen) onChange(""); // the slash text was a command, not a message
    setOpenMenu(null);
    setActive(0);
    ref.current?.focus();
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (menuOpen && items.length) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setActive((a) => (a + 1) % items.length);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setActive((a) => (a - 1 + items.length) % items.length);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        run(items[active]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        if (openMenu) setOpenMenu(null);
        else onChange("");
        return;
      }
    }
    // Shell-style history recall — only when no palette is open and the caret is at the very
    // start (Up) or very end (Down), so it never hijacks normal multi-line cursor movement.
    if (e.key === "ArrowUp" && !menuOpen && history.length) {
      const el = ref.current;
      if (el && el.selectionStart === 0 && el.selectionEnd === 0) {
        e.preventDefault();
        if (histIdx === -1) draftRef.current = value;
        const next = histIdx === -1 ? history.length - 1 : Math.max(0, histIdx - 1);
        setHistIdx(next);
        onChange(history[next]);
        return;
      }
    }
    if (e.key === "ArrowDown" && !menuOpen && histIdx !== -1) {
      const el = ref.current;
      if (el && el.selectionStart === value.length && el.selectionEnd === value.length) {
        e.preventDefault();
        const next = histIdx + 1;
        if (next >= history.length) {
          setHistIdx(-1);
          onChange(draftRef.current);
        } else {
          setHistIdx(next);
          onChange(history[next]);
        }
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (canSend) onSend();
    }
  }

  const menuTitle = slashOpen ? "Commands" : openMenu === "model" ? "Model" : openMenu === "effort" ? "Reasoning" : "Skill";

  return (
    <div ref={rootRef} className="relative">
      {menuOpen && (
        <div className="absolute bottom-full left-0 z-20 mb-2 w-[min(24rem,90vw)] overflow-hidden rounded-2xl border border-border bg-bg-elevated p-1.5 shadow-lg">
          <div className="px-2.5 py-1.5 text-[11px] uppercase tracking-wide text-text-faint">{menuTitle}</div>
          {items.map((c, i) => (
            <button
              key={`${c.kind}:${c.key}`}
              onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => {
                e.preventDefault();
                run(c);
              }}
              className={`flex w-full flex-col gap-0.5 rounded-xl px-2.5 py-2 text-left transition-colors ${
                i === active ? "bg-black/[0.05] dark:bg-white/[0.06]" : ""
              }`}
            >
              <div className="flex items-center gap-2">
                <span className="text-[13.5px] font-medium text-text">{c.name}</span>
                <span className="font-mono text-[11px] text-text-faint">{c.kind === "session" ? "/new" : `/${c.key}`}</span>
                {c.posture && (
                  <span className="rounded border border-border px-1 py-px text-[10px] text-text-muted">{c.posture}</span>
                )}
                {c.selected && <span className="ml-auto text-[11px] text-accent">selected</span>}
              </div>
              <span className="text-[12px] leading-snug text-text-muted">{c.hint}</span>
            </button>
          ))}
        </div>
      )}

      <div className="rounded-[26px] border border-border-strong bg-bg-input px-2.5 pb-2 pt-2 shadow-sm transition-colors focus-within:border-text-faint">
        {attachments.length > 0 && (
          <div className="flex flex-wrap gap-1.5 px-1.5 pb-1.5 pt-1">
            {attachments.map((a) => (
              <span
                key={a.name}
                className="flex items-center gap-1.5 rounded-lg border border-border bg-bg-elevated px-2 py-1 text-[11.5px] text-text-muted"
              >
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none">
                  <path d="M14 3v4a1 1 0 0 0 1 1h4M5 3h9l5 5v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" />
                </svg>
                <span className="max-w-[180px] truncate">{a.name}</span>
                <span className="text-text-faint">
                  {Math.max(1, Math.round((a.content.length * (a.encoding === "base64" ? 0.75 : 1)) / 1024))}k
                </span>
                <button onClick={() => onRemoveAttachment(a.name)} className="ml-0.5 text-text-faint hover:text-text" aria-label={`Remove ${a.name}`}>
                  ×
                </button>
              </span>
            ))}
          </div>
        )}
        {micError && (
          <div className="flex items-start gap-1.5 px-2 pb-1 pt-0.5 text-[11.5px] text-red-500/90" role="alert">
            <span className="leading-snug">{micError}</span>
            <button onClick={() => setMicError(null)} className="ml-auto shrink-0 text-text-faint hover:text-text" aria-label="Dismiss">
              ×
            </button>
          </div>
        )}
        <textarea
          ref={ref}
          data-jarvis-composer
          rows={1}
          value={value}
          onChange={(e) => {
            setHistIdx(-1); // a real keystroke leaves history-browsing mode
            onChange(e.target.value);
          }}
          onKeyDown={onKeyDown}
          placeholder="Reply to Jarvis…  (press / for commands)"
          className="max-h-60 w-full resize-none bg-transparent px-2 py-1.5 text-[0.975rem] leading-relaxed text-text placeholder:text-text-faint focus:outline-none"
        />

        <div className="flex items-center justify-between gap-2 pl-1">
          <div className="flex items-center gap-1">
            {/* attach files */}
            <input
              ref={fileInputRef}
              type="file"
              multiple
              hidden
              onChange={onPickFiles}
              accept=".pdf,.json,.csv,.txt,.md,.sql,.tsv,.log,.yaml,.yml,.xml,.png,.jpg,.jpeg,.gif,.webp,application/pdf,text/*,application/json,image/*"
            />
            <button
              onClick={() => fileInputRef.current?.click()}
              data-tip="Attach files"
              aria-label="Attach files"
              className="tip tip-up flex items-center rounded-lg px-1.5 py-1 text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
                <path d="M21.4 11.05 12.25 20.2a5 5 0 0 1-7.07-7.07l9.19-9.19a3 3 0 1 1 4.24 4.24l-9.2 9.19a1 1 0 0 1-1.41-1.41l8.48-8.49" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
            {/* mic — voice input */}
            {canMic && (
              <button
                onClick={toggleMic}
                data-tip={listening ? "Listening… click to stop" : "Speak your message"}
                aria-label={listening ? "Stop listening" : "Voice input"}
                aria-pressed={listening}
                className={`tip tip-up flex items-center rounded-lg px-1.5 py-1 transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
                  listening ? "arc-active text-accent" : "text-text-muted hover:text-text"
                }`}
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
                  <rect x="9" y="3" width="6" height="11" rx="3" stroke="currentColor" strokeWidth="1.8" />
                  <path d="M5 11a7 7 0 0 0 14 0M12 18v3" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
                </svg>
              </button>
            )}
            {/* live waveform driven by real mic amplitude while dictating */}
            {listening && <WaveBars level={micLevel} className="ml-0.5 text-accent" />}
            {/* skill picker */}
            <button
              onClick={() => setOpenMenu((o) => (o === "skill" ? null : "skill"))}
              className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-[12.5px] text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
            >
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none">
                <path d="M4 6h16M4 12h16M4 18h10" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
              </svg>
              <span>{selected ? selected.name : "Skill"}</span>
            </button>
            <span className="text-text-faint">·</span>
            {/* model picker */}
            <button
              onClick={() => setOpenMenu((o) => (o === "model" ? null : "model"))}
              className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-[12.5px] text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
            >
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none">
                <circle cx="12" cy="12" r="4" stroke="currentColor" strokeWidth="2" />
                <path d="M12 2v3M12 19v3M2 12h3M19 12h3" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
              </svg>
              <span>{selectedModel ? selectedModel.name : "Model"}</span>
            </button>
            {efforts.length > 0 && onSelectEffort && (
              <>
                <span className="text-text-faint">·</span>
                {/* reasoning effort picker */}
                <button
                  onClick={() => setOpenMenu((o) => (o === "effort" ? null : "effort"))}
                  title="Reasoning effort — cost vs depth for this prompt"
                  className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-[12.5px] text-text-muted transition-colors hover:bg-black/[0.04] hover:text-text dark:hover:bg-white/[0.05]"
                >
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none">
                    <path d="M12 3a6 6 0 0 0-4 10.5V16h8v-2.5A6 6 0 0 0 12 3ZM9 19h6M10 21h4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                  <span>{selectedEffort ? selectedEffort.name : "Reasoning"}</span>
                </button>
              </>
            )}
          </div>

          <button
            onClick={() => (streaming ? onStop() : onSend())}
            disabled={!streaming && !canSend}
            aria-label={streaming ? "Stop" : "Send"}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-accent text-accent-ink transition-opacity disabled:cursor-not-allowed disabled:opacity-30"
          >
            {streaming ? (
              <span className="h-3 w-3 rounded-[3px] bg-current" />
            ) : (
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
                <path d="M12 19V5M12 5l-6 6M12 5l6 6" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            )}
          </button>
        </div>
      </div>
    </div>
  );
}
