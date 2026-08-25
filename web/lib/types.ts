// Shape of one assistant turn, built up from the streamed events. An assistant message is an
// ordered list of parts so thinking, tool calls and prose interleave exactly as they arrived.

export type TextPart = { kind: "text"; text: string };
export type ThinkingPart = { kind: "thinking"; text: string };
export type ToolPart = {
  kind: "tool";
  id: string;
  name: string;
  summary: string;
  input: Record<string, unknown>;
  result?: { ok: boolean; text: string };
};
export type Part = TextPart | ThinkingPart | ToolPart;

export type Role = "user" | "assistant" | "system";

export type Blast = {
  workspace_only: boolean;
  repo_write: boolean;
  gh_pr: boolean;
  db: "none" | "demo" | "prod-replica";
  db_writes: "deny" | "gated-apply";
};
export type Skill = { id: string; name: string; desc: string; mode: string; blast?: Blast };
export type Model = { id: string; name: string; desc: string };

export type TurnMeta = {
  model?: string; // the model that actually ran this turn (Auto shows what it picked)
  cost?: number;
  sessionCost?: number;
  inTokens?: number;
  outTokens?: number;
  subtype?: string;
  isError?: boolean;
  quip?: string; // rare dry JARVIS aside on an outcome extreme (cheap-clean / expensive-failed)
};

export type Message = {
  id: string;
  role: Role;
  parts: Part[];
  ts?: number; // epoch ms — when the request was sent (user) / the response completed (assistant)
  streaming?: boolean;
  elapsed?: number; // seconds the turn has been running (from heartbeat), shown while streaming
  attachments?: string[]; // names of files the user attached (user messages)
  error?: string;
  warning?: string; // calibrated pushback voiced before a risky run (advisory, not a block)
  drift?: string[]; // skill-DNA drift: tools the skill used that it never had before
  driftSkill?: string; // which skill drifted — needed to accept the tools into its baseline
  replayed?: boolean; // rebuilt from history/a task — embedded action cards render inert
  meta?: TurnMeta;
};

// Result of POST /api/apply (dry-run preview or real commit). `kind` "sql" carries row counts;
// "python" carries the script's stdout in `output`.
export type ApplyResult = {
  ok: boolean;
  committed: boolean;
  kind?: "sql" | "python";
  total_rows?: number;
  statements?: { sql: string; rowcount: number }[];
  output?: string;
  exit_code?: number | null;
  error: string | null;
};

// Events emitted by the Python SSE bridge (runner/server.py).
export type ChatEvent =
  | { type: "start"; skill: string; mode: string; model: string; effort: string | null }
  | { type: "block_start"; index: number; block: "text" | "thinking" }
  | { type: "text"; index: number; delta: string }
  | { type: "thinking"; index: number; delta: string }
  | { type: "tool_use"; id: string; name: string; summary: string; input: Record<string, unknown> }
  | { type: "tool_result"; tool_id: string; ok: boolean; text: string }
  | {
      type: "done";
      subtype: string;
      is_error: boolean;
      cost: number;
      session_cost: number;
      turns: number;
      in_tokens: number;
      out_tokens: number;
      quip?: string;
    }
  | { type: "saved"; status: string; pr_url: string | null }
  | { type: "heartbeat"; elapsed: number }
  | { type: "drift_warning"; skill: string; new_tools: string[] }
  | { type: "warning"; message: string }
  // Jarvis chose a different skill for this task (autonomous routing).
  | { type: "skill_switch"; from: string; to: string; name?: string; via: string; confidence: string; reason: string }
  // The model self-upgraded its capabilities via a [JARVIS:...] directive (skill/model/unlock/effort).
  | { type: "capability_upgrade"; directives: Record<string, string>; skill: string; unlock: boolean; model: string; effort: string | null }
  // A write skill Jarvis can't autonomously unlock — running read-only, asking for permission.
  | { type: "approval_needed"; skill: string; action_class: string; target: string; message: string }
  // This kind of task has a poor track record — Jarvis is deliberately trying a different approach.
  | { type: "approach"; text: string; resolved: number; total: number }
  // The run hit a governor (cost/turn cap) and stopped gracefully; partial findings remain above.
  | { type: "exhausted"; reason: string | null; message: string; skill: string }
  // An incident on an autonomous write class auto-revoked its standing grant.
  | { type: "autonomy_demoted"; action_class: string; message: string }
  | { type: "error"; message: string };
