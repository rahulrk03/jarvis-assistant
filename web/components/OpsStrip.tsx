"use client";

// Mission-control strip for a live run — pinned above the composer while streaming, so a
// long agent run reads as "JARVIS is running the workshop", not a chat spinner. Shows the
// current tool with its one-line summary, the tool count, and elapsed time, driven by the
// same events as the spoken tool narration so eye and ear agree.

const TOOL_ICON: Record<string, string> = {
  Read: "▤", Write: "✎", Edit: "✎", Grep: "⌕", Glob: "⌕", Bash: "❯",
  WebSearch: "⌾", WebFetch: "⌾", Task: "◈",
};

export function OpsStrip({
  tool,
  count,
  elapsed,
  model,
}: {
  tool: { name: string; summary: string } | null;
  count: number;
  elapsed: number;
  model?: string; // the brain running this turn — Auto's pick, visible at a glance
}) {
  return (
    <div className="relative mb-2 overflow-hidden rounded-xl border border-accent/25 bg-accent/[0.04] px-3 py-1.5 font-mono text-[12px] text-text-muted">
      {/* slow accent sweep — the strip itself feels alive while the run goes */}
      <div className="ops-sweep pointer-events-none absolute inset-y-0 w-24" aria-hidden />
      <div className="flex items-center gap-2">
        <span className="relative flex h-2 w-2 shrink-0" aria-hidden>
          <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-accent opacity-60" />
          <span className="relative inline-flex h-2 w-2 rounded-full bg-accent" />
        </span>
        {tool ? (
          <>
            <span className="shrink-0 text-accent">{TOOL_ICON[tool.name] ?? "◇"} {tool.name}</span>
            <span className="min-w-0 flex-1 truncate">{tool.summary || "working"}</span>
          </>
        ) : (
          <span className="min-w-0 flex-1 truncate">reasoning…</span>
        )}
        <span className="shrink-0 tabular-nums text-text-faint">
          {model ? `${model.replace(/^claude-/, "")} · ` : ""}
          {count > 0 ? `${count} tool${count === 1 ? "" : "s"} · ` : ""}
          {Math.round(elapsed)}s
        </span>
      </div>
    </div>
  );
}
