"use client";

import type { Blast } from "@/lib/types";

// Makes the agent's access model visible and tangible: for the active skill, show what it CAN
// touch (files / repo / PR / database) — and light each node up as the agent actually touches it
// during a run. Nobody else visualises agent permissions live. Data: the skill's Profile (blast);
// "touched" is derived from the run's tool_use events (mapped to resource categories) by Chat.
type Node = { key: string; label: string; allowed: boolean; detail?: string };

export function blastNodes(b: Blast): Node[] {
  return [
    { key: "files", label: b.workspace_only ? "Workspace" : "Files", allowed: true,
      detail: b.workspace_only ? "confined to the personal workspace" : "read-only unless writes unlocked" },
    { key: "repo", label: "Repo write", allowed: b.repo_write, detail: "edits in an isolated clone" },
    { key: "pr", label: "Open PR", allowed: b.gh_pr },
    { key: "db", label: b.db === "none" ? "No DB" : `DB (${b.db})`, allowed: b.db !== "none",
      detail: b.db === "none" ? undefined : b.db_writes === "gated-apply" ? "writes gated" : "read-only" },
  ];
}

export function BlastRadius({ blast, touched }: { blast: Blast; touched: Set<string> }) {
  const nodes = blastNodes(blast);
  return (
    <div className="mb-2 flex flex-wrap items-center gap-1.5 text-[11px]" title="Blast radius — what this skill can touch; nodes light up as it does">
      <span className="text-text-faint">Access:</span>
      {nodes.map((n) => {
        const lit = touched.has(n.key) && n.allowed;
        return (
          <span
            key={n.key}
            title={n.detail}
            className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 transition-colors ${
              !n.allowed
                ? "border-border text-text-faint line-through opacity-50"
                : lit
                  ? "border-accent bg-accent/10 text-accent"
                  : "border-border text-text-muted"
            }`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${!n.allowed ? "bg-text-faint" : lit ? "bg-accent" : "bg-text-faint/60"} ${lit ? "animate-pulse" : ""}`} />
            {n.label}
          </span>
        );
      })}
    </div>
  );
}

// Map a tool name + summary to the blast-radius node it touches (for live footprint lighting).
export function resourceForTool(name: string, summary?: string): string | null {
  const s = `${name} ${summary ?? ""}`.toLowerCase();
  if (/\bgh\b|pull request|\bpr\b/.test(s)) return "pr";
  if (/psql|select |postgres|\.sql|query/.test(s)) return "db";
  if (name === "Edit" || name === "Write" || name === "NotebookEdit") return "repo";
  if (["Read", "Glob", "Grep", "Bash"].includes(name)) return "files";
  return null;
}
