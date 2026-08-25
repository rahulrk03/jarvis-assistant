"use client";

import { useCallback, useEffect, useState } from "react";
import { useEscape } from "@/lib/useEscape";

type RunSummary = { id: string; skill: string | null; steps: number; ts: number };
type Step = { tool: string; summary?: string; ok?: boolean };
type Run = { id: string; skill: string | null; cost?: number | null; steps: Step[] };

// Time-travel debugging for agent runs: pick a past run and scrub forward/back through its exact
// tool-call sequence. Data: GET /api/runs (list) + /api/runs/{id} (steps), captured by the bridge.
export function RunReplay({
  open,
  onClose,
  onBranch,
}: {
  open: boolean;
  onClose: () => void;
  onBranch?: (prompt: string, skill: string | null) => void;
}) {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [cursor, setCursor] = useState(0);

  useEffect(() => {
    if (!open) return;
    fetch("/api/runs")
      .then((r) => r.json())
      .then((d: { runs: RunSummary[] }) => setRuns(d.runs ?? []))
      .catch(() => {});
  }, [open]);

  const load = useCallback((id: string) => {
    fetch(`/api/runs/${encodeURIComponent(id)}`)
      .then((r) => r.json())
      .then((d: Run) => {
        setRun(d);
        setCursor(Math.max(0, (d.steps?.length ?? 1) - 1));
      })
      .catch(() => setRun(null));
  }, []);

  useEscape(onClose, open);

  if (!open) return null;
  const steps = run?.steps ?? [];

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-label="Run replay">
      <div className="absolute inset-0 bg-black/30" onClick={onClose} />
      <div className="relative flex h-full w-[min(46rem,96vw)] flex-col border-l border-border bg-bg-elevated shadow-xl">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <span className="text-[15px] font-semibold text-text">Run replay</span>
          <button onClick={onClose} aria-label="Close" className="rounded-lg px-2 py-1 text-text-faint hover:bg-black/[0.05] hover:text-text dark:hover:bg-white/[0.06]">×</button>
        </div>
        <div className="flex min-h-0 flex-1">
          <ul className="w-52 shrink-0 overflow-y-auto border-r border-border py-1">
            {runs.map((r) => (
              <li key={r.id}>
                <button
                  onClick={() => load(r.id)}
                  className={`block w-full px-3 py-1.5 text-left transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${run?.id === r.id ? "bg-black/[0.04] dark:bg-white/[0.05]" : ""}`}
                >
                  <div className="truncate text-[12.5px] text-text">{r.skill ?? "run"}</div>
                  <div className="text-[11px] text-text-faint">{r.steps} step{r.steps === 1 ? "" : "s"}</div>
                </button>
              </li>
            ))}
            {runs.length === 0 && <li className="px-3 py-2 text-[12px] text-text-faint">No runs recorded yet.</li>}
          </ul>
          <div className="flex min-w-0 flex-1 flex-col p-4">
            {run && steps.length > 0 ? (
              <>
                <div className="mb-3 flex items-center gap-3">
                  <input
                    type="range"
                    min={0}
                    max={steps.length - 1}
                    value={cursor}
                    onChange={(e) => setCursor(Number(e.target.value))}
                    className="flex-1 accent-[var(--accent)]"
                  />
                  <span className="shrink-0 font-mono text-[12px] text-text-muted">
                    {cursor + 1}/{steps.length}
                  </span>
                </div>
                <div className="mb-3 flex items-center gap-2">
                  <button onClick={() => setCursor((c) => Math.max(0, c - 1))} className="rounded-md border border-border px-2 py-1 text-[12px] text-text-muted hover:text-text">← Prev</button>
                  <button onClick={() => setCursor((c) => Math.min(steps.length - 1, c + 1))} className="rounded-md border border-border px-2 py-1 text-[12px] text-text-muted hover:text-text">Next →</button>
                  {onBranch && (
                    <button
                      onClick={() => {
                        const trail = steps
                          .slice(0, cursor + 1)
                          .map((s, i) => `${i + 1}. ${s.tool}${s.summary ? ` (${s.summary})` : ""}`)
                          .join("\n");
                        onBranch(
                          `Branch from a previous ${run?.skill ?? "run"} at step ${cursor + 1}. ` +
                            `The run did:\n${trail}\n\nTake a different approach from here: `,
                          run?.skill ?? null,
                        );
                        onClose();
                      }}
                      className="ml-auto rounded-md border border-accent/50 px-2 py-1 text-[12px] text-accent hover:opacity-80"
                      title="Start a new turn continuing from this step with a different approach"
                    >
                      ⑂ Branch here
                    </button>
                  )}
                </div>
                <ol className="min-h-0 flex-1 space-y-1 overflow-y-auto">
                  {steps.map((s, i) => (
                    <li
                      key={i}
                      onClick={() => setCursor(i)}
                      className={`cursor-pointer rounded-lg border px-3 py-1.5 text-[12.5px] transition-colors ${
                        i === cursor
                          ? "border-accent bg-accent/5"
                          : i < cursor
                            ? "border-border opacity-60"
                            : "border-border opacity-30"
                      }`}
                    >
                      <span className={`font-medium ${s.ok === false ? "text-red-500" : "text-text"}`}>{s.tool}</span>
                      {s.summary && <span className="ml-2 font-mono text-[11.5px] text-text-muted">{s.summary}</span>}
                    </li>
                  ))}
                </ol>
              </>
            ) : (
              <div className="flex flex-1 items-center justify-center text-[13px] text-text-faint">
                {run ? "No steps in this run." : "Select a run to scrub through its tool calls."}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
