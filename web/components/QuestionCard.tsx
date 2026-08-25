"use client";

import { useState } from "react";

// A selectable question the assistant asked as its final output (via a ```ask-question fenced JSON
// block). Sibling of ApprovalCard: instead of the model deciding mid-turn, it stops and asks; the
// user picks an option (or types a custom answer) and that becomes the next turn's input. This is
// the convention-based realization of interactive questions — no SDK callback, so it sidesteps the
// "Stream closed" issue entirely (ARCH §3 "ask → end turn → re-trigger", made selectable).
export function QuestionCard({
  question,
  options,
  onAnswer,
}: {
  question: string;
  options: string[];
  onAnswer?: (answer: string) => void;
}) {
  const [picked, setPicked] = useState<string | null>(null);
  const [custom, setCustom] = useState("");

  const choose = (answer: string) => {
    if (picked) return;
    setPicked(answer);
    onAnswer?.(answer);
  };

  return (
    <div className="my-2 rounded-xl border border-accent/40 bg-accent/[0.04] px-3.5 py-3">
      <p className="text-[13px] font-medium text-text">{question}</p>
      <div className="mt-2 flex flex-wrap gap-1.5">
        {options.map((opt, i) => (
          <button
            key={i}
            disabled={!!picked}
            onClick={() => choose(opt)}
            className={`rounded-full border px-3 py-1 text-[12px] transition-opacity ${
              picked === opt
                ? "border-accent bg-accent text-accent-ink"
                : "border-border text-text-muted hover:border-accent hover:text-text disabled:opacity-40"
            }`}
          >
            {opt}
          </button>
        ))}
      </div>
      {!picked && onAnswer && (
        <div className="mt-2 flex items-center gap-2">
          <input
            value={custom}
            onChange={(e) => setCustom(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && custom.trim() && choose(custom.trim())}
            placeholder="…or type your own answer"
            className="flex-1 rounded-md border border-border bg-bg-elevated px-2.5 py-1 text-[12px] text-text outline-none focus:border-accent"
          />
          <button
            disabled={!custom.trim()}
            onClick={() => custom.trim() && choose(custom.trim())}
            className="rounded-md bg-accent px-2.5 py-1 text-[12px] text-accent-ink transition-opacity hover:opacity-90 disabled:opacity-40"
          >
            Send
          </button>
        </div>
      )}
      {picked && <p className="mt-2 text-[11.5px] text-text-faint">Answered: {picked}</p>}
    </div>
  );
}
