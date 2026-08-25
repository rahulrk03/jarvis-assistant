"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useEscape } from "@/lib/useEscape";

import { DATE_FILTER_ALL, DateFilter, matchStamp, type DateFilterValue } from "./DateFilter";

type Summary = { id: string; title: string; turns: number; updated: number };
type Turn = { ts: number; prompt: string; response: string; cost?: number | null };
type Hit = { source: string; name: string; session?: string | null; ts?: number; snippet: string };

// A slide-in panel to browse past conversations (persisted server-side). Pick a session to view
// its turns, then "Resume" to continue it — the agent is re-hydrated with the prior context.
// Survives refresh/restart, unlike the in-memory session.
export function HistoryDrawer({
  open,
  onClose,
  onResume,
}: {
  open: boolean;
  onClose: () => void;
  onResume?: (id: string, turns: Turn[]) => void;
}) {
  const [sessions, setSessions] = useState<Summary[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [dateFilter, setDateFilter] = useState<DateFilterValue>(DATE_FILTER_ALL);
  // Full-text search over stored conversations (local FTS on the bridge — free, instant).
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<Hit[] | null>(null); // null = not searching

  useEffect(() => {
    if (!open) return;
    fetch("/api/sessions")
      .then((r) => r.json())
      .then((d: { sessions: Summary[] }) => setSessions(d.sessions ?? []))
      .catch(() => {});
  }, [open]);

  useEffect(() => {
    const text = q.trim();
    if (text.length < 3) {
      setHits(null);
      return;
    }
    const t = setTimeout(() => {
      fetch(`/api/recall?q=${encodeURIComponent(text)}&source=transcript&limit=12`)
        .then((r) => r.json())
        .then((d: { hits?: Hit[] }) => setHits(d.hits ?? []))
        .catch(() => setHits([]));
    }, 300);
    return () => clearTimeout(t);
  }, [q]);

  const load = useCallback((id: string) => {
    setActive(id);
    fetch(`/api/sessions/${encodeURIComponent(id)}`)
      .then((r) => r.json())
      .then((d) => setTurns(d.turns ?? []))
      .catch(() => setTurns([]));
  }, []);

  const years = useMemo(() => {
    const ys = new Set<number>();
    for (const s of sessions) if (s.updated) ys.add(new Date(s.updated * 1000).getFullYear());
    return [...ys].sort((a, b) => b - a);
  }, [sessions]);
  const visible = sessions.filter((s) => matchStamp(s.updated, dateFilter));

  useEscape(onClose, open);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-label="History">
      <div className="absolute inset-0 bg-black/30" onClick={onClose} />
      <div className="relative flex h-full w-[min(46rem,96vw)] flex-col border-l border-border bg-bg-elevated shadow-xl">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div className="flex items-center gap-3">
            <span className="text-[15px] font-semibold text-text">History</span>
            <DateFilter value={dateFilter} onChange={setDateFilter} years={years} />
          </div>
          <div className="flex items-center gap-2">
            {active && turns.length > 0 && onResume && (
              <button
                onClick={() => onResume(active, turns)}
                className="rounded-full bg-accent px-3 py-1 text-[12px] text-accent-ink transition-opacity hover:opacity-90"
                title="Continue this conversation — JARVIS picks up with the prior context"
              >
                Resume
              </button>
            )}
            <button onClick={onClose} aria-label="Close" className="rounded-lg px-2 py-1 text-text-faint hover:bg-black/[0.05] hover:text-text dark:hover:bg-white/[0.06]">
              ×
            </button>
          </div>
        </div>
        <div className="border-b border-border px-3 py-2">
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search all conversations…"
            className="w-full rounded-lg border border-border bg-bg-input px-3 py-1.5 text-[12.5px] text-text placeholder:text-text-faint focus:border-accent focus:outline-none"
          />
        </div>
        <div className="flex min-h-0 flex-1">
          <ul className="w-56 shrink-0 overflow-y-auto border-r border-border py-1">
            {hits !== null ? (
              <>
                {hits.map((h, i) => (
                  <li key={i}>
                    <button
                      onClick={() => h.session && load(h.session)}
                      className={`block w-full px-3 py-1.5 text-left transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
                        active === h.session ? "bg-black/[0.04] dark:bg-white/[0.05]" : ""
                      }`}
                    >
                      <div className="truncate text-[12.5px] text-text">{h.name}</div>
                      <div className="line-clamp-2 text-[11px] leading-snug text-text-faint">{h.snippet}</div>
                    </button>
                  </li>
                ))}
                {hits.length === 0 && (
                  <li className="px-3 py-2 text-[12px] text-text-faint">No conversations match.</li>
                )}
              </>
            ) : (
              <>
            {visible.map((s) => (
              <li key={s.id}>
                <button
                  onClick={() => load(s.id)}
                  className={`block w-full px-3 py-1.5 text-left transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
                    active === s.id ? "bg-black/[0.04] dark:bg-white/[0.05]" : ""
                  }`}
                >
                  <div className="truncate text-[12.5px] text-text">{s.title}</div>
                  <div className="text-[11px] text-text-faint">
                    {s.turns} turn{s.turns === 1 ? "" : "s"}
                    {s.updated
                      ? ` · ${new Date(s.updated * 1000).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" })}`
                      : ""}
                  </div>
                </button>
              </li>
            ))}
            {visible.length === 0 && (
              <li className="px-3 py-2 text-[12px] text-text-faint">
                {sessions.length === 0 ? "No saved sessions yet." : "No sessions match the date filter."}
              </li>
            )}
              </>
            )}
          </ul>
          <div className="min-w-0 flex-1 overflow-y-auto p-4">
            {active ? (
              turns.length ? (
                <div className="space-y-5">
                  {turns.map((t, i) => (
                    <div key={i} className="space-y-1.5">
                      <div className="rounded-xl bg-user-bubble px-3 py-2 text-[13px] text-text">{t.prompt}</div>
                      <div className="whitespace-pre-wrap px-1 text-[13px] leading-relaxed text-text-muted">
                        {t.response || <span className="italic text-text-faint">(no text response)</span>}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="flex h-full items-center justify-center text-[13px] text-text-faint">Empty session.</div>
              )
            ) : (
              <div className="flex h-full items-center justify-center text-[13px] text-text-faint">
                Select a conversation to view it.
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
