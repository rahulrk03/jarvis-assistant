import type { ApplyResult } from "./types";
import { BRIDGE } from "./stream";

export type ApplyConfig = { targets: string[]; prod_allowed: boolean; confirm_token: string };

// Fetch the apply config (targets, prod flag, confirm token) advertised by the bridge.
export async function fetchApplyConfig(): Promise<ApplyConfig | null> {
  try {
    const d = await (await fetch(`${BRIDGE}/api/health`)).json();
    return d.apply ?? null;
  } catch {
    return null;
  }
}

// Run the approved SQL. commit=false is a dry-run (rolls back) that returns affected counts;
// commit=true executes for real and needs the typed confirmation token.
export async function applySql(opts: {
  sql: string;
  target: string;
  commit: boolean;
  confirm?: string;
  kind?: "sql" | "python";
}): Promise<ApplyResult> {
  const res = await fetch(`${BRIDGE}/api/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      sql: opts.sql,
      target: opts.target,
      commit: opts.commit,
      confirm: opts.confirm,
      kind: opts.kind ?? "sql",
    }),
  });
  if (!res.ok) return { ok: false, committed: false, error: `bridge ${res.status}` };
  return res.json();
}
