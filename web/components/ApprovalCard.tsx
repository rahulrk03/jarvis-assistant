"use client";

import { useEffect, useState } from "react";
import type { ApplyResult } from "@/lib/types";
import { applySql, fetchApplyConfig, type ApplyConfig } from "@/lib/apply";
import { speak } from "@/lib/voice";
import { sfxClick } from "@/lib/sfx";

// Renders a proposed ```apply-sql block as a human-in-the-loop approval card: shows the exact
// SQL, auto-previews affected row counts via a rolled-back dry-run, and requires picking a
// target + typing the confirmation token before it will COMMIT. The agent never executes this —
// only the operator, here.
// `inert` renders the card dormant — for messages replayed from history/tasks, where the
// change may be long settled: no spoken announcement and no automatic dry-run against the DB
// until the operator explicitly re-arms it.
export function ApprovalCard({ sql, kind = "sql", inert = false }: { sql: string; kind?: "sql" | "python"; inert?: boolean }) {
  const isPy = kind === "python";
  const [armed, setArmed] = useState(!inert);
  const [cfg, setCfg] = useState<ApplyConfig | null>(null);
  const [target, setTarget] = useState<string>("");
  const [preview, setPreview] = useState<ApplyResult | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [confirm, setConfirm] = useState("");
  const [state, setState] = useState<"idle" | "applying" | "done" | "denied">("idle");
  const [result, setResult] = useState<ApplyResult | null>(null);

  const isProd = !!target && target.toLowerCase() !== "demo";

  // Announce that a write is awaiting the operator's approval (live cards only — a replayed
  // card must not speak, and StrictMode double-invocation is absorbed by the armed gate).
  useEffect(() => {
    if (!armed || inert) return;
    sfxClick();
    speak(isPy ? "A script is ready and awaiting your approval, sir." : "A database change awaits your approval, sir.");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [armed]);

  // Load config + auto dry-run on the first target.
  useEffect(() => {
    if (!armed) return;
    let live = true;
    fetchApplyConfig().then((c) => {
      if (!live || !c) return;
      setCfg(c);
      setTarget(c.targets[0] ?? "");
    });
    return () => {
      live = false;
    };
  }, [armed]);

  async function runPreview(t: string) {
    if (!t) return;
    setPreviewing(true);
    setPreview(null);
    const r = await applySql({ sql, target: t, commit: false, kind });
    setPreview(r);
    setPreviewing(false);
  }

  useEffect(() => {
    if (target && state === "idle") runPreview(target);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target]);

  const confirmOk = cfg ? confirm.trim() === cfg.confirm_token : false;
  const prodBlocked = isProd && cfg && !cfg.prod_allowed;
  const canApply = state === "idle" && confirmOk && !prodBlocked && !previewing && preview?.ok;

  async function approve() {
    setState("applying");
    const r = await applySql({ sql, target, commit: true, confirm, kind });
    setResult(r);
    setState("done");
  }

  if (!armed) {
    return (
      <div className="my-3 overflow-hidden rounded-2xl border border-border bg-bg-elevated/60">
        <div className="flex items-center justify-between gap-2 border-b border-border px-3.5 py-2 text-[12px] text-text-muted">
          <span>Approval card from an earlier session — dormant (it may already be settled)</span>
          <button
            onClick={() => setArmed(true)}
            className="shrink-0 rounded-lg border border-border px-2.5 py-1 text-[12px] text-text transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05]"
          >
            Re-arm
          </button>
        </div>
        <pre className="max-h-52 overflow-auto px-3.5 py-2.5 text-[12.5px] leading-relaxed text-text-muted">
          <code>{sql}</code>
        </pre>
      </div>
    );
  }

  if (state === "denied") {
    return (
      <div className="my-2 rounded-xl border border-border bg-bg-elevated px-3 py-2 text-[12.5px] text-text-muted">
        Change dismissed — nothing was applied.
      </div>
    );
  }

  return (
    <div className="my-3 overflow-hidden rounded-2xl border border-amber-500/40 bg-amber-500/[0.04]">
      <div className="flex items-center gap-2 border-b border-amber-500/20 px-3.5 py-2 text-[12px] font-medium text-amber-600 dark:text-amber-400">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none">
          <path d="M12 9v4m0 4h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
        Approval required — {isPy ? "run script" : "database write"}
      </div>

      <pre className="max-h-72 overflow-auto px-3.5 py-2.5 text-[12.5px] leading-relaxed text-text">
        <code>{sql}</code>
      </pre>

      <div className="space-y-2.5 border-t border-amber-500/20 px-3.5 py-3">
        {/* target + dry-run counts */}
        <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
          <span className="text-text-muted">Target</span>
          <select
            value={target}
            onChange={(e) => {
              setTarget(e.target.value);
              setConfirm("");
            }}
            disabled={state !== "idle"}
            className="rounded-lg border border-border bg-bg-input px-2 py-1 text-text"
          >
            {cfg?.targets.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
          <span className="text-text-faint">
            {previewing
              ? isPy
                ? "· dry-running…"
                : "· counting affected rows…"
              : preview?.ok
                ? isPy
                  ? "· dry-run ok (output below)"
                  : `· would affect ${preview.total_rows ?? 0} row${preview.total_rows === 1 ? "" : "s"} (dry-run)`
                : preview?.error
                  ? `· dry-run failed: ${preview.error}`
                  : ""}
          </span>
        </div>

        {/* python: the dry-run script output */}
        {isPy && preview?.output && (
          <pre className="max-h-52 overflow-auto rounded-lg bg-black/[0.04] px-2.5 py-2 text-[11.5px] leading-relaxed text-text-muted dark:bg-white/[0.05]">
            {preview.output}
          </pre>
        )}

        {/* sql: per-statement counts */}
        {!isPy && preview?.ok && (preview.statements?.length ?? 0) > 1 && (
          <div className="text-[11.5px] text-text-faint">
            {preview.statements!.map((s, i) => (
              <div key={i} className="truncate font-mono">
                {s.rowcount >= 0 ? `${s.rowcount} rows · ` : ""}
                {s.sql.slice(0, 80)}
              </div>
            ))}
          </div>
        )}

        {prodBlocked && (
          <div className="rounded-lg bg-amber-500/10 px-2.5 py-1.5 text-[12px] text-amber-700 dark:text-amber-300">
            Prod writes are disabled. Set <code>JARVIS_ALLOW_PROD_APPLY=on</code> on the bridge to enable, then retry.
          </div>
        )}

        {state === "done" ? (
          <div
            className={`space-y-1.5 rounded-lg px-2.5 py-1.5 text-[12.5px] ${
              result?.committed ? "bg-green-500/10 text-green-700 dark:text-green-400" : "bg-red-500/10 text-red-600 dark:text-red-400"
            }`}
          >
            <div>
              {result?.committed
                ? isPy
                  ? `✅ Script applied to ${target}.`
                  : `✅ Applied to ${target} — ${result.total_rows ?? 0} row${result.total_rows === 1 ? "" : "s"} changed.`
                : `Not applied — ${result?.error ?? "unknown error"}`}
            </div>
            {isPy && result?.output && (
              <pre className="max-h-52 overflow-auto rounded bg-black/[0.06] px-2 py-1.5 text-[11px] leading-relaxed text-text-muted dark:bg-white/[0.06]">
                {result.output}
              </pre>
            )}
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <input
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              placeholder={`type ${cfg?.confirm_token ?? "APPLY"} to confirm`}
              disabled={state !== "idle" || !!prodBlocked}
              className="w-44 rounded-lg border border-border bg-bg-input px-2.5 py-1.5 text-[12.5px] text-text placeholder:text-text-faint focus:outline-none"
            />
            <button
              onClick={approve}
              disabled={!canApply}
              className="rounded-lg bg-amber-600 px-3 py-1.5 text-[12.5px] font-medium text-white transition-opacity disabled:cursor-not-allowed disabled:opacity-40"
            >
              {state === "applying" ? "Applying…" : isProd ? `Approve & apply to ${target}` : "Approve & apply"}
            </button>
            <button
              onClick={() => setState("denied")}
              disabled={state !== "idle"}
              className="rounded-lg px-3 py-1.5 text-[12.5px] text-text-muted transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05]"
            >
              Dismiss
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
