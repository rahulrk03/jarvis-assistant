"use client";

// A minimal always-visible vitals readout (bottom-left), like the heads-up display in Tony's
// helmet: model, skill, session cost, status, memory. Collapsed to a small pill by default;
// expands on hover. Pure presentation from state the Chat already holds.
export function Vitals({
  model,
  skill,
  sessionCost,
  streaming,
  elapsed,
  memoryFiles,
}: {
  model?: string;
  skill?: string;
  sessionCost: number;
  streaming: boolean;
  elapsed: number;
  memoryFiles?: number;
}) {
  const rows: [string, string][] = [
    ["Model", model ?? "—"],
    ["Skill", skill ?? "—"],
    ["Status", streaming ? `working · ${elapsed.toFixed(0)}s` : "idle"],
    ["Session", `$${sessionCost < 0.01 ? sessionCost.toFixed(4) : sessionCost.toFixed(3)}`],
    ["Memory", memoryFiles != null ? `${memoryFiles} files` : "—"],
  ];

  return (
    <div className="group fixed bottom-3 left-3 z-20 select-none">
      <div className="flex items-center gap-1.5 rounded-full border border-border bg-bg-elevated/90 px-2.5 py-1 text-[11px] text-text-muted shadow-sm backdrop-blur">
        <span className={`h-1.5 w-1.5 rounded-full ${streaming ? "bg-accent" : "bg-text-faint"} ${streaming ? "animate-pulse" : ""}`} />
        <span className="font-mono">vitals</span>
      </div>
      <div className="pointer-events-none absolute bottom-full left-0 mb-1.5 w-52 origin-bottom-left scale-95 rounded-xl border border-border bg-bg-elevated/95 p-2.5 opacity-0 shadow-lg backdrop-blur transition-all group-hover:scale-100 group-hover:opacity-100">
        {rows.map(([k, v]) => (
          <div key={k} className="flex justify-between gap-3 py-0.5 text-[11.5px]">
            <span className="text-text-faint">{k}</span>
            <span className="truncate font-mono text-text">{v}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
