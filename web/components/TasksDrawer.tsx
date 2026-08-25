"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useEscape } from "@/lib/useEscape";

import { DATE_FILTER_ALL, DateFilter, matchStamp, type DateFilterValue } from "./DateFilter";

export type Task = {
  id: string;
  prompt: string;
  skill?: string | null;
  status: string;
  created?: number;
  run_at?: number | null;
  schedule?: string | null;
  started?: number;
  finished?: number;
  cost?: number | null;
  summary?: string;
  last_summary?: string;
  approval?: string;
  source?: string;
  report?: string;
  fresh?: boolean;  // true = completed since last morning brief; drives the header badge
};

type MissionTask = { id: string; status: string; summary: string; skill?: string | null; cost?: number | null };
type Mission = {
  root: { id: string; prompt: string; title?: string; kind?: string | null; source?: string | null; status?: string };
  tasks: MissionTask[];
  cost: number;
  prs: string[];
  open: boolean;
  latest: number;
};
type TrustRates = Record<string, { agree: number; total: number; rate: number }>;

const STATUS_LABEL: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  done: "Done",
  error: "Failed",
  needs_approval: "Needs approval",
  denied: "Denied",
  cancelled: "Cancelled",
};

const STATUS_CLASS: Record<string, string> = {
  queued: "text-text-faint",
  running: "text-accent",
  done: "text-emerald-500",
  error: "text-red-500",
  needs_approval: "text-amber-500",
};

function when(t: Task): string {
  const ts = t.finished || t.started || t.run_at || t.created;
  return ts
    ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })
    : "";
}

// The report file is "# Task <id>\n\n**Prompt:** …\n\n---\n\n<agent output>" — show just the output.
export function reportBody(report?: string): string {
  if (!report) return "";
  const cut = report.indexOf("\n---\n");
  return cut >= 0 ? report.slice(cut + 5).trim() : report.trim();
}

// A slide-in panel over the task ledger (background jobs the scheduler runs). Pick a task to see
// what the agent did and its result; "Discuss" opens it as a chat session (`job-<id>`) so the
// operator can review the work and keep talking about that specific task.
export function TasksDrawer({
  open,
  onClose,
  onDiscuss,
}: {
  open: boolean;
  onClose: () => void;
  onDiscuss?: (task: Task, body: string) => void;
}) {
  const [tasksList, setTasksList] = useState<Task[]>([]);
  const [active, setActive] = useState<Task | null>(null);
  const [deciding, setDeciding] = useState(false);
  const [dateFilter, setDateFilter] = useState<DateFilterValue>(DATE_FILTER_ALL);
  // The Delegation Ledger: lineage-grouped missions + the trust dial (shadow agreement).
  const [view, setView] = useState<"missions" | "tasks">("missions");
  const [missionsList, setMissionsList] = useState<Mission[]>([]);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [trust, setTrust] = useState<TrustRates>({});

  const refresh = useCallback(() => {
    fetch("/api/jobs?limit=200")
      .then((r) => r.json())
      .then((d: { tasks: Task[] }) => setTasksList((d.tasks ?? []).slice().reverse()))
      .catch(() => {});
    fetch("/api/missions")
      .then((r) => r.json())
      .then((d: { missions?: Mission[] }) => setMissionsList(d.missions ?? []))
      .catch(() => {});
    fetch("/api/shadow")
      .then((r) => r.json())
      .then((d: { rates?: TrustRates }) => setTrust(d.rates ?? {}))
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (open) refresh();
  }, [open, refresh]);

  const load = useCallback((id: string) => {
    fetch(`/api/jobs/${encodeURIComponent(id)}`)
      .then((r) => r.json())
      .then((t: Task) => setActive(t))
      .catch(() => {});
  }, []);

  const decide = useCallback(
    (id: string, verb: "approve" | "deny") => {
      setDeciding(true);
      fetch(`/api/jobs/${encodeURIComponent(id)}/${verb}`, { method: "POST" })
        .then(() => {
          refresh();
          load(id);
        })
        .catch(() => {})
        .finally(() => setDeciding(false));
    },
    [refresh, load],
  );

  const taskStamp = (t: Task) => t.finished || t.started || t.run_at || t.created;
  const years = useMemo(() => {
    const ys = new Set<number>();
    for (const t of tasksList) {
      const ts = taskStamp(t);
      if (ts) ys.add(new Date(ts * 1000).getFullYear());
    }
    return [...ys].sort((a, b) => b - a);
  }, [tasksList]);
  const visible = tasksList.filter((t) => matchStamp(taskStamp(t), dateFilter));

  useEscape(onClose, open);

  if (!open) return null;

  const body = reportBody(active?.report);
  const discussable = !!active && !!(body || active.summary || active.last_summary);

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-label="Tasks">
      <div className="absolute inset-0 bg-black/30" onClick={onClose} />
      <div className="relative flex h-full w-[min(46rem,96vw)] flex-col border-l border-border bg-bg-elevated shadow-xl">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div className="flex items-center gap-3">
            <span className="text-[15px] font-semibold text-text">Delegation</span>
            <div className="flex rounded-lg border border-border p-0.5 text-[11.5px]">
              {(["missions", "tasks"] as const).map((v) => (
                <button
                  key={v}
                  onClick={() => setView(v)}
                  aria-pressed={view === v}
                  className={`rounded-md px-2 py-0.5 capitalize transition-colors ${
                    view === v ? "bg-accent text-accent-ink" : "text-text-muted hover:text-text"
                  }`}
                >
                  {v}
                </button>
              ))}
            </div>
            {view === "tasks" && <DateFilter value={dateFilter} onChange={setDateFilter} years={years} />}
          </div>
          <div className="flex items-center gap-2">
            {discussable && onDiscuss && (
              <button
                onClick={() => onDiscuss(active!, body)}
                className="rounded-full bg-accent px-3 py-1 text-[12px] text-accent-ink transition-opacity hover:opacity-90"
                title="Open this task as a conversation — review the work and keep talking about it"
              >
                Discuss
              </button>
            )}
            <button
              onClick={onClose}
              aria-label="Close"
              className="rounded-lg px-2 py-1 text-text-faint hover:bg-black/[0.05] hover:text-text dark:hover:bg-white/[0.06]"
            >
              ×
            </button>
          </div>
        </div>
        {Object.keys(trust).length > 0 && (
          <div className="border-b border-border px-4 py-1.5 text-[11.5px] text-text-faint">
            Trust dial:{" "}
            {Object.entries(trust).map(([domain, r], i) => (
              <span key={domain}>
                {i > 0 && " · "}
                <span className="text-text-muted">{domain}</span>{" "}
                <span className={r.rate >= 0.9 ? "text-emerald-500" : "text-text-faint"}>
                  {r.agree}/{r.total} ({Math.round(r.rate * 100)}%)
                </span>
              </span>
            ))}
            <span className="ml-1">— how often my predicted verdict matched yours</span>
          </div>
        )}
        <div className="flex min-h-0 flex-1">
          <ul className="w-64 shrink-0 overflow-y-auto border-r border-border py-1">
            {view === "missions" ? (
              <>
                {missionsList.map((m) => (
                  <li key={m.root.id} className="border-b border-border/50">
                    <button
                      onClick={() => setExpanded(expanded === m.root.id ? null : m.root.id)}
                      className="block w-full px-3 py-1.5 text-left transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05]"
                    >
                      <div className="flex items-center gap-1.5">
                        <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${m.open ? "bg-accent" : "bg-emerald-500/70"}`} />
                        <span className="truncate text-[12.5px] text-text">
                          {m.root.title ?? (m.root.kind ? m.root.kind.replace(/_/g, " ") : m.root.prompt)}
                        </span>
                      </div>
                      <div className="flex items-center gap-2 pl-3 text-[11px] text-text-faint">
                        <span>{m.tasks.length} task{m.tasks.length === 1 ? "" : "s"}</span>
                        {m.cost > 0 && <span className="font-mono tabular-nums">${m.cost.toFixed(2)}</span>}
                        {m.prs.length > 0 && <span className="text-accent">{m.prs.length} PR{m.prs.length === 1 ? "" : "s"}</span>}
                      </div>
                    </button>
                    {expanded === m.root.id && (
                      <ul className="pb-1">
                        {m.tasks.map((mt) => (
                          <li key={mt.id}>
                            <button
                              onClick={() => load(mt.id)}
                              className={`block w-full py-1 pl-7 pr-3 text-left transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
                                active?.id === mt.id ? "bg-black/[0.04] dark:bg-white/[0.05]" : ""
                              }`}
                            >
                              <div className="truncate text-[11.5px] text-text-muted">
                                {mt.summary || mt.skill || mt.id}
                              </div>
                              <span className={`text-[10.5px] ${STATUS_CLASS[mt.status] ?? "text-text-faint"}`}>
                                {STATUS_LABEL[mt.status] ?? mt.status}
                              </span>
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </li>
                ))}
                {missionsList.length === 0 && (
                  <li className="px-3 py-2 text-[12px] text-text-faint">Nothing delegated yet.</li>
                )}
              </>
            ) : (
              <>
            {visible.map((t) => (
              <li key={t.id}>
                <button
                  onClick={() => load(t.id)}
                  className={`block w-full px-3 py-1.5 text-left transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
                    active?.id === t.id ? "bg-black/[0.04] dark:bg-white/[0.05]" : ""
                  }`}
                >
                  <div className="truncate text-[12.5px] text-text">{t.prompt}</div>
                  <div className="flex items-center gap-2 text-[11px] text-text-faint">
                    <span className={STATUS_CLASS[t.status] ?? "text-text-faint"}>
                      {STATUS_LABEL[t.status] ?? t.status}
                    </span>
                    <span>{when(t)}</span>
                    {typeof t.cost === "number" && <span className="font-mono tabular-nums">${t.cost.toFixed(2)}</span>}
                  </div>
                </button>
              </li>
            ))}
            {visible.length === 0 && (
              <li className="px-3 py-2 text-[12px] text-text-faint">
                {tasksList.length === 0 ? "No tasks yet." : "No tasks match the date filter."}
              </li>
            )}
              </>
            )}
          </ul>
          <div className="min-w-0 flex-1 overflow-y-auto p-4">
            {active ? (
              <div className="space-y-4">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-text-faint">
                  <span className={`font-medium ${STATUS_CLASS[active.status] ?? ""}`}>
                    {STATUS_LABEL[active.status] ?? active.status}
                  </span>
                  {active.skill && <span>{active.skill}</span>}
                  <span>{when(active)}</span>
                  {typeof active.cost === "number" && (
                    <span className="font-mono tabular-nums">${active.cost.toFixed(4)}</span>
                  )}
                  {active.schedule && <span>↻ {active.schedule}</span>}
                </div>
                <div className="rounded-xl bg-user-bubble px-3 py-2 text-[13px] text-text">{active.prompt}</div>
                {active.status === "needs_approval" && (
                  <div className="space-y-2 rounded-xl border border-amber-500/40 bg-amber-500/5 px-3 py-2">
                    <div className="text-[13px] text-text">{active.approval || "Awaiting your approval."}</div>
                    <div className="flex gap-2">
                      <button
                        disabled={deciding}
                        onClick={() => decide(active.id, "approve")}
                        className="rounded-full bg-accent px-3 py-1 text-[12px] text-accent-ink transition-opacity hover:opacity-90 disabled:opacity-50"
                      >
                        Approve
                      </button>
                      <button
                        disabled={deciding}
                        onClick={() => decide(active.id, "deny")}
                        className="rounded-full border border-border px-3 py-1 text-[12px] text-text-muted hover:bg-black/[0.04] disabled:opacity-50 dark:hover:bg-white/[0.05]"
                      >
                        Deny
                      </button>
                    </div>
                  </div>
                )}
                {(active.summary || active.last_summary) && (
                  <div className="text-[13px] font-medium text-text">{active.summary || active.last_summary}</div>
                )}
                {body ? (
                  <div className="whitespace-pre-wrap px-1 text-[13px] leading-relaxed text-text-muted">{body}</div>
                ) : (
                  <div className="text-[12.5px] italic text-text-faint">
                    {active.status === "running" || (active.status === "queued" && !active.finished)
                      ? "No output yet — the run hasn't finished."
                      : "(no detailed output recorded for this run — recurring system tasks keep findings from their next run onward)"}
                  </div>
                )}
              </div>
            ) : (
              <div className="flex h-full items-center justify-center text-[13px] text-text-faint">
                Select a task to review what the agent did.
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
