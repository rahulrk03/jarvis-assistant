"use client";

import { useState } from "react";
import type { Message } from "@/lib/types";
import { ApprovalCard } from "./ApprovalCard";
import { CopyButton, downloadText } from "./CopyButton";
import { Logo } from "./Logo";
import { Markdown } from "./Markdown";
import { QuestionCard } from "./QuestionCard";
import { ThinkingBlock } from "./ThinkingBlock";
import { ToolCall } from "./ToolCall";

// The assistant's prose (text parts only) — what Copy/Download act on.
function assistantText(message: Message): string {
  return message.parts.map((p) => (p.kind === "text" ? p.text : "")).join("").trim();
}

// Lowest confidence the model flagged anywhere in its prose (low < medium), or null if none /
// only high-confidence. Surfaced as a small chip so JARVIS signals what it's unsure about.
function lowestConfidence(text: string): "low" | "medium" | null {
  const found = new Set((text.match(/\[confidence:\s*(low|medium|high)\]/gi) ?? []).map((m) => m.toLowerCase()));
  if ([...found].some((m) => m.includes("low"))) return "low";
  if ([...found].some((m) => m.includes("medium"))) return "medium";
  return null;
}

type Seg = {
  type: "md" | "apply" | "pending" | "question";
  content: string;
  lang?: "sql" | "python";
  question?: string;
  options?: string[];
};

// Parse an ```ask-question fenced JSON block ({question, options:[...]}) into a question seg, or
// null if the JSON is malformed. Options may be strings or {label}/{value} objects.
function parseQuestion(body: string): Seg | null {
  try {
    const obj = JSON.parse(body.trim());
    const q = typeof obj.question === "string" ? obj.question : null;
    const raw = Array.isArray(obj.options) ? obj.options : [];
    const options = raw
      .map((o: unknown) =>
        typeof o === "string" ? o : o && typeof o === "object" ? String((o as { label?: string; value?: string }).label ?? (o as { value?: string }).value ?? "") : "",
      )
      .filter(Boolean);
    if (!q || options.length === 0) return null;
    return { type: "question", content: body, question: q, options };
  } catch {
    return null;
  }
}

// Split a text part around ```apply-sql / ```apply-python and ```ask-question blocks, so each
// renders as its own interactive card instead of raw code. An unclosed block (mid-stream) shows a
// placeholder.
function splitApply(text: string): Seg[] {
  const segs: Seg[] = [];
  const re = /```(apply-(?:sql|python)|ask-question)[^\n]*\n([\s\S]*?)```/g;
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) segs.push({ type: "md", content: text.slice(last, m.index) });
    if (m[1] === "ask-question") {
      segs.push(parseQuestion(m[2]) ?? { type: "md", content: m[0] });
    } else {
      const lang = m[1] === "apply-python" ? "python" : "sql";
      segs.push({ type: "apply", content: m[2].trim(), lang });
    }
    last = re.lastIndex;
  }
  const tail = text.slice(last);
  const open = tail.search(/```(apply-|ask-question)/);
  if (open !== -1) {
    if (open > 0) segs.push({ type: "md", content: tail.slice(0, open) });
    segs.push({ type: "pending", content: "" });
  } else if (tail) {
    segs.push({ type: "md", content: tail });
  }
  return segs;
}

// Animated "still working" line driven by heartbeat elapsed — keeps the UI alive during model
// thinking gaps, with the arc-reactor logo pulsing.
function Working({ elapsed, tools }: { elapsed?: number; tools?: number }) {
  return (
    <div className="flex items-center gap-2 py-1 text-[12.5px] text-text-muted">
      <span className="text-accent">
        <Logo size={15} animated />
      </span>
      <span className="animate-pulse">
        Working{elapsed ? ` · ${Math.round(elapsed)}s` : "…"}
        {tools ? ` · ${tools} tool${tools === 1 ? "" : "s"}` : ""}
      </span>
    </div>
  );
}

// Per-message datetime stamp: "14:32" for today, "8 Jul, 14:32" this year, full date otherwise.
function fmtStamp(ts: number): string {
  const d = new Date(ts);
  const now = new Date();
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === now.toDateString()) return time;
  const opts: Intl.DateTimeFormatOptions = { day: "numeric", month: "short" };
  if (d.getFullYear() !== now.getFullYear()) opts.year = "numeric";
  return `${d.toLocaleDateString([], opts)}, ${time}`;
}

function UserMessage({ message }: { message: Message }) {
  const text = message.parts.map((p) => (p.kind === "text" ? p.text : "")).join("");
  return (
    <div className="group flex flex-col items-end gap-1">
      {message.attachments && message.attachments.length > 0 && (
        <div className="flex flex-wrap justify-end gap-1.5">
          {message.attachments.map((name) => (
            <span key={name} className="flex items-center gap-1.5 rounded-lg border border-border bg-bg-elevated px-2 py-1 text-[11.5px] text-text-muted">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none">
                <path d="M14 3v4a1 1 0 0 0 1 1h4M5 3h9l5 5v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" />
              </svg>
              <span className="max-w-[180px] truncate">{name}</span>
            </span>
          ))}
        </div>
      )}
      {text && (
        <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl bg-user-bubble px-4 py-2.5 text-[0.975rem] leading-relaxed text-text">
          {text}
        </div>
      )}
      {message.ts != null && <span className="select-none text-[10.5px] text-text-faint">{fmtStamp(message.ts)}</span>}
      {text && (
        <div className="opacity-0 transition-opacity group-hover:opacity-100">
          <CopyButton text={text} />
        </div>
      )}
    </div>
  );
}

// A compact horizontal activity feed of the run's tool calls (Read → Grep → Bash …) — gives a
// long run a sense of purposeful progress rather than a loading screen. Driven by the tool parts.
function ToolTimeline({ message, elapsed }: { message: Message; elapsed?: number }) {
  const tools = message.parts.filter((p) => p.kind === "tool") as Extract<Message["parts"][number], { kind: "tool" }>[];
  if (tools.length < 2) return null;
  return (
    <div className="mb-1.5 flex flex-wrap items-center gap-1 text-[11px] text-text-faint">
      {tools.map((t, i) => (
        <span key={i} className="flex items-center gap-1">
          {i > 0 && <span className="opacity-50">→</span>}
          <span
            className={`rounded px-1.5 py-0.5 font-mono ${
              t.result === undefined
                ? "bg-accent/10 text-accent"
                : t.result.ok
                  ? "bg-black/[0.04] text-text-muted dark:bg-white/[0.05]"
                  : "bg-red-500/10 text-red-500"
            }`}
          >
            {t.name}
          </span>
        </span>
      ))}
      {message.streaming && elapsed ? <span className="ml-1 tabular-nums">· {Math.round(elapsed)}s</span> : null}
    </div>
  );
}

function FeedbackButtons({ onFeedback }: { onFeedback: (s: "up" | "down") => void }) {
  const [picked, setPicked] = useState<"up" | "down" | null>(null);
  const choose = (s: "up" | "down") => {
    setPicked(s);
    onFeedback(s);
  };
  return (
    <>
      <button
        type="button"
        onClick={() => choose("up")}
        title="Good response"
        aria-label="Thumbs up"
        aria-pressed={picked === "up"}
        className={`inline-flex items-center rounded-md px-1 py-0.5 transition-colors hover:bg-black/[0.05] dark:hover:bg-white/[0.06] ${picked === "up" ? "text-accent" : "text-text-faint hover:text-text"}`}
      >
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none">
          <path d="M7 10v10H4V10h3Zm0 0 4-7a2 2 0 0 1 2 2v3h4.5a2 2 0 0 1 2 2.3l-1 6A2 2 0 0 1 16.5 20H7" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" />
        </svg>
      </button>
      <button
        type="button"
        onClick={() => choose("down")}
        title="Bad response"
        aria-label="Thumbs down"
        aria-pressed={picked === "down"}
        className={`inline-flex items-center rounded-md px-1 py-0.5 transition-colors hover:bg-black/[0.05] dark:hover:bg-white/[0.06] ${picked === "down" ? "text-accent" : "text-text-faint hover:text-text"}`}
      >
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" style={{ transform: "rotate(180deg)" }}>
          <path d="M7 10v10H4V10h3Zm0 0 4-7a2 2 0 0 1 2 2v3h4.5a2 2 0 0 1 2 2.3l-1 6A2 2 0 0 1 16.5 20H7" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" />
        </svg>
      </button>
    </>
  );
}

function AssistantMessage({ message, onFeedback, onAnswer }: { message: Message; onFeedback?: (turnId: string, s: "up" | "down") => void; onAnswer?: (answer: string) => void }) {
  const streaming = message.streaming;
  const empty = message.parts.length === 0;
  // The caret sits at the tail of the final text part while it's still streaming.
  const lastTextIdx = (() => {
    for (let i = message.parts.length - 1; i >= 0; i--) if (message.parts[i].kind === "text") return i;
    return -1;
  })();

  const raw = assistantText(message);
  const toolCount = message.parts.reduce((n, p) => (p.kind === "tool" ? n + 1 : n), 0);
  const confidence = !streaming ? lowestConfidence(raw) : null;
  // A GitHub PR the run opened — surfaced as a dedicated button, not just an inline link.
  const prUrl = raw.match(/https?:\/\/github\.com\/[^/\s)]+\/[^/\s)]+\/pull\/\d+/)?.[0] ?? null;

  return (
    <div className="group flex gap-3.5">
      <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-accent text-accent-ink">
        <Logo size={16} />
      </div>

      <div className="relative min-w-0 flex-1 pt-0.5">
        {!streaming && raw && (
          <span className="sigil-fade pointer-events-none absolute -bottom-1 right-0 text-text-faint" aria-hidden>
            <Logo size={18} />
          </span>
        )}
        {empty && streaming && <Working elapsed={message.elapsed} />}

        <ToolTimeline message={message} elapsed={message.elapsed} />

        {message.parts.map((part, i) => {
          if (part.kind === "thinking")
            return <ThinkingBlock key={i} text={part.text} streaming={streaming && i === message.parts.length - 1} />;
          if (part.kind === "tool") return <ToolCall key={i} part={part} />;
          // Text part: render markdown, but split out ```apply-sql blocks into approval cards.
          return (
            <div key={i} className="relative">
              {splitApply(part.text).map((seg, j) =>
                seg.type === "apply" ? (
                  <ApprovalCard key={j} sql={seg.content} kind={seg.lang ?? "sql"} inert={message.replayed} />
                ) : seg.type === "question" ? (
                  <QuestionCard key={j} question={seg.question ?? ""} options={seg.options ?? []} onAnswer={onAnswer} />
                ) : seg.type === "pending" ? (
                  <div key={j} className="my-2 text-[12.5px] text-text-faint">⏳ preparing…</div>
                ) : (
                  <Markdown key={j}>{seg.content}</Markdown>
                ),
              )}
              {streaming && i === lastTextIdx && <span className="caret">&nbsp;</span>}
            </div>
          );
        })}

        {/* still-working indicator while streaming after some output already showed */}
        {streaming && !empty && <Working elapsed={message.elapsed} tools={toolCount} />}

        {message.warning && (
          <div className="mt-1 rounded-lg border border-amber-400/40 bg-amber-400/5 px-3 py-2 text-[12.5px] text-amber-700 dark:text-amber-400">
            ⚠️ {message.warning}
          </div>
        )}

        {message.drift && message.drift.length > 0 && (
          <DriftCard tools={message.drift} skill={message.driftSkill} />
        )}

        {message.error && (
          <div className="glitch-flash mt-1 rounded-lg border border-accent/40 bg-accent/5 px-3 py-2 text-[13px] text-accent">
            {message.error}
          </div>
        )}

        {confidence && (
          <div className="mt-2">
            <span
              title="JARVIS flagged part of this answer as uncertain — worth verifying."
              className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] ${
                confidence === "low"
                  ? "border-red-400/40 text-red-500"
                  : "border-amber-400/40 text-amber-600 dark:text-amber-400"
              }`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${confidence === "low" ? "bg-red-500" : "bg-amber-500"}`} />
              {confidence === "low" ? "Low confidence in places" : "Medium confidence in places"}
            </span>
          </div>
        )}

        {/* Dedicated PR button when the response produced a GitHub pull request. */}
        {!streaming && prUrl && (
          <div className="mt-2">
            <a
              href={prUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-full border border-accent/40 px-3 py-1 text-[12px] text-accent transition-opacity hover:opacity-80"
            >
              Open pull request →
            </a>
          </div>
        )}

        {/* Rare dry JARVIS aside on an outcome extreme. */}
        {message.meta?.quip && (
          <p className="mt-2 select-none text-[12px] italic text-text-muted">— {message.meta.quip}</p>
        )}

        {(message.meta || (!streaming && message.ts != null)) && !message.error && (
          <div className="mt-2 select-none text-[11px] text-text-faint">
            {message.ts != null && fmtStamp(message.ts)}
            {message.meta?.model && `${message.ts != null ? " · " : ""}${message.meta.model.replace(/^claude-/, "")}`}
            {message.meta?.cost != null && ` · $${message.meta.cost.toFixed(4)}`}
            {message.meta?.inTokens != null &&
              ` · ${(message.meta.inTokens / 1000).toFixed(1)}k in / ${((message.meta.outTokens ?? 0) / 1000).toFixed(1)}k out`}
          </div>
        )}

        {!streaming && raw && (
          <div className="mt-1.5 flex items-center gap-1 opacity-0 transition-opacity group-hover:opacity-100">
            <CopyButton text={raw} />
            {onFeedback && <FeedbackButtons onFeedback={(s) => onFeedback(message.id, s)} />}
            <button
              type="button"
              onClick={() =>
                downloadText(raw, `jarvis-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.md`)
              }
              title="Download response as Markdown"
              aria-label="Download response"
              className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-text-faint transition-colors hover:bg-black/[0.05] hover:text-text dark:hover:bg-white/[0.06]"
            >
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none">
                <path d="M12 4v11m0 0 4-4m-4 4-4-4M5 19h14" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
              .md
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

function SystemMessage({ message }: { message: Message }) {
  const text = message.parts.map((p) => (p.kind === "text" ? p.text : "")).join("");
  return (
    <div className="flex justify-center">
      <span className="rounded-full border border-border bg-bg-elevated px-3 py-1 text-[12px] text-text-muted">
        {text}
      </span>
    </div>
  );
}

export function MessageView({ message, onFeedback, onAnswer }: { message: Message; onFeedback?: (turnId: string, s: "up" | "down") => void; onAnswer?: (answer: string) => void }) {
  if (message.role === "user") return <UserMessage message={message} />;
  if (message.role === "system") return <SystemMessage message={message} />;
  return <AssistantMessage message={message} onFeedback={onFeedback} onAnswer={onAnswer} />;
}

// The skill-DNA drift warning, with the close-the-loop action: accepting the new tools into
// the baseline (otherwise a legitimately evolved skill would warn on every run forever).
function DriftCard({ tools, skill }: { tools: string[]; skill?: string }) {
  const [state, setState] = useState<"idle" | "saving" | "accepted" | "failed">("idle");
  const accept = () => {
    if (!skill) return;
    setState("saving");
    fetch("/api/dna/accept", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ skill, tools }),
    })
      .then((r) => setState(r.ok ? "accepted" : "failed"))
      .catch(() => setState("failed"));
  };
  if (state === "accepted") {
    return (
      <div className="mt-1 rounded-lg border border-border bg-bg-elevated px-3 py-2 text-[12.5px] text-text-muted">
        ✓ Baseline updated — <span className="font-mono">{tools.join(", ")}</span> is now part of this skill’s expected behaviour.
      </div>
    );
  }
  return (
    <div className="mt-1 flex flex-wrap items-center gap-2 rounded-lg border border-amber-400/40 bg-amber-400/5 px-3 py-2 text-[12.5px] text-amber-700 dark:text-amber-400">
      <span>
        ⚠️ This skill’s behaviour drifted from its baseline — it used{" "}
        <span className="font-mono">{tools.join(", ")}</span>, which it has never used before. Worth a review.
      </span>
      {skill && (
        <button
          onClick={accept}
          disabled={state === "saving"}
          className="ml-auto shrink-0 rounded-md border border-amber-500/50 px-2 py-0.5 text-[11.5px] transition-colors hover:bg-amber-400/10 disabled:opacity-50"
        >
          {state === "saving" ? "Accepting…" : state === "failed" ? "Failed — retry" : "This is fine — accept"}
        </button>
      )}
    </div>
  );
}
