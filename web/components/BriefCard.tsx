"use client";

import { useEffect, useRef, useState } from "react";
import { speak } from "@/lib/voice";

type AgendaItem = { task_id: string; text: string; run_at: number };

export type BriefItem = {
  priority: number;
  text: string;
  url?: string | null;
  action?: string;
  label?: string; // verb for the action button ("Continue", "Draft skill") — defaults to "Do it"
  key?: string;
  skill?: string; // when set, tapping the action switches to this skill first (e.g. skill-builder)
  tier?: string; // human-readable priority tier (Critical / Needs you / Intelligence / FYI)
  promote?: string; // an earned action class — render a one-tap "Grant" calling /api/autonomy/promote
  open?: string; // tap-through target: "tasks" makes the whole row open the Delegation drawer
};

// Tier chips carry the urgency visually — Critical reads hot, FYI reads quiet.
const TIER_CHIP: Record<string, string> = {
  Critical: "bg-red-500/[0.12] text-red-600 dark:text-red-400",
  "Needs you": "bg-accent/[0.14] text-accent",
  Intelligence: "bg-black/[0.06] text-text-faint dark:bg-white/[0.08]",
  FYI: "bg-black/[0.04] text-text-faint dark:bg-white/[0.05]",
};
export type Brief = {
  greeting: string;
  away_secs: number | null;
  items: BriefItem[];
  memory?: { files?: number };
};

// The morning briefing JARVIS volunteers on load: an absence-aware greeting and up to five
// prioritized items. Spoken once on appear (greeting + a short summary), and dismissable.
export function BriefCard({
  brief,
  onDismiss,
  onAction,
  onOpenTasks,
}: {
  brief: Brief;
  onDismiss: () => void;
  onAction?: (prompt: string, item: BriefItem) => void;
  onOpenTasks?: () => void; // tap-through for items flagged open: "tasks" → Delegation drawer
}) {
  // The Morning Sync's forward half: what Jarvis intends to do today, each line vetoable.
  const [agenda, setAgenda] = useState<AgendaItem[]>([]);
  const spokenRef = useRef("");
  useEffect(() => {
    fetch("/api/agenda")
      .then((r) => r.json())
      .then((d: { items?: AgendaItem[]; spoken?: string }) => {
        setAgenda(d.items ?? []);
        spokenRef.current = d.spoken ?? "";
      })
      .catch(() => {});
  }, []);

  const veto = (id: string) => {
    setAgenda((prev) => prev.filter((a) => a.task_id !== id));
    fetch(`/api/jobs/${encodeURIComponent(id)}`, { method: "DELETE" }).catch(() => {});
  };

  const spoke = useRef(false);
  useEffect(() => {
    if (spoke.current) return;
    spoke.current = true;
    const lead = brief.items[0]?.text;
    speak(lead ? `${brief.greeting} ${lead}` : brief.greeting);
    // The intent sentence follows the report — queued, so it never cuts the greeting off.
    // Small delay lets the agenda fetch land; if it hasn't, the day speaks for itself.
    const t = setTimeout(() => {
      if (spokenRef.current) speak(spokenRef.current, false);
    }, 1200);
    return () => clearTimeout(t);
  }, [brief]);

  return (
    <div className="relative w-full rounded-2xl border border-border bg-bg-elevated px-4 py-3 text-left shadow-sm">
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss briefing"
        className="absolute right-2 top-2 rounded-md px-1.5 py-0.5 text-text-faint transition-colors hover:bg-black/[0.05] hover:text-text dark:hover:bg-white/[0.06]"
      >
        ×
      </button>
      <p className="pr-6 text-[14px] font-medium text-text">{brief.greeting}</p>
      {brief.items.length > 0 && (
        <ul className="mt-2 space-y-1.5">
          {brief.items.map((it, i) => (
            <li
              key={i}
              className={`flex gap-2 rounded-lg text-[13px] text-text-muted ${
                it.open && onOpenTasks
                  ? "-mx-1.5 cursor-pointer px-1.5 py-0.5 transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05]"
                  : ""
              }`}
              onClick={it.open === "tasks" && onOpenTasks ? onOpenTasks : undefined}
              role={it.open && onOpenTasks ? "button" : undefined}
              tabIndex={it.open && onOpenTasks ? 0 : undefined}
              onKeyDown={
                it.open === "tasks" && onOpenTasks
                  ? (e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        onOpenTasks();
                      }
                    }
                  : undefined
              }
            >
              <span className="mt-[3px] h-1.5 w-1.5 shrink-0 rounded-full bg-accent/70" />
              <span>
                {it.tier && (
                  <span
                    className={`mr-1.5 rounded px-1 py-px text-[10px] font-medium uppercase tracking-wide ${
                      TIER_CHIP[it.tier] ?? TIER_CHIP.FYI
                    }`}
                  >
                    {it.tier}
                  </span>
                )}
                {it.url ? (
                  <a href={it.url} target="_blank" rel="noopener noreferrer" className="text-accent underline underline-offset-2">
                    {it.text}
                  </a>
                ) : (
                  it.text
                )}
                {it.open === "tasks" && onOpenTasks && (
                  <span className="ml-1.5 text-[11px] text-accent">View →</span>
                )}
                {it.promote && (
                  <button
                    onClick={() => {
                      fetch("/api/autonomy/promote", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ action_class: it.promote }),
                      }).catch(() => {});
                    }}
                    className="ml-2 rounded-md bg-accent px-2 py-0.5 text-[11px] text-accent-ink transition-opacity hover:opacity-90"
                  >
                    Grant
                  </button>
                )}
                {it.action && onAction && (
                  <button
                    onClick={(e) => {
                      e.stopPropagation(); // don't also fire the row's tap-through
                      onAction(it.action!, it);
                    }}
                    className="ml-2 rounded-md bg-accent px-2 py-0.5 text-[11px] text-accent-ink transition-opacity hover:opacity-90"
                  >
                    {it.label ?? "Do it"}
                  </button>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
      {agenda.length > 0 && (
        <div className="mt-3 border-t border-border pt-2">
          <p className="text-[11px] font-medium uppercase tracking-wide text-text-faint">
            Today I intend to
          </p>
          <ul className="mt-1.5 space-y-1">
            {agenda.map((a) => (
              <li key={a.task_id} className="group flex items-start gap-2 text-[12.5px] text-text-muted">
                <span className="mt-[5px] h-1 w-1 shrink-0 rounded-full bg-accent/50" />
                <span className="flex-1">{a.text}</span>
                <button
                  onClick={() => veto(a.task_id)}
                  title="Veto — don't do this"
                  aria-label={`Veto: ${a.text}`}
                  className="rounded px-1 text-text-faint opacity-0 transition-opacity hover:text-red-500 group-hover:opacity-100"
                >
                  ✕
                </button>
              </li>
            ))}
          </ul>
          <p className="mt-1.5 text-[10.5px] text-text-faint">
            Silence is consent for granted work — ✕ vetoes a line.
          </p>
        </div>
      )}
    </div>
  );
}
