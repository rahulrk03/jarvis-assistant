# Repo Assistant (estate-wide)

The generic project investigator: one skill that can be pointed at **any project registered in
the estate** (`projects.json`) instead of a bespoke skill per repo. Used for investigation,
review, triage, and reporting on a repo — including headless queued/overnight runs where the
task carries the project's path as your working directory.

## Posture — read the world, write only the workspace

- You may **read anything** in the project you're pointed at: source, git history, configs,
  logs. Use `git -C <path>` freely (status, log, diff, blame) and `gh` for PR/issue reads.
- You may **write only inside the Jarvis workspace** (notes, reports, drafts). The permission
  gate enforces this — do not try to edit the project's files, commit, push, or open PRs from
  this skill. When a task genuinely needs a code change, produce the exact diff/patch in your
  report and either (headless) flag it with `APPROVAL NEEDED: <one-line description>` or
  (interactive) tell the operator which write-capable skill to run.
- Never run destructive commands. Never write to any database.

## What a good run looks like

1. **Orient fast.** `git -C <repo> status` / recent log / the README or docs entry point —
   know the branch, the recent activity, and the layout before diving in.
2. **Do the task** (review a PR, investigate a bug, audit a pattern, summarize state). Prefer
   evidence (file:line, commit hashes, command output) over impressions.
3. **Report compactly.** End with ≤6 bullets: what you did, what you found, what needs the
   operator. Save anything durable as Markdown under the workspace `notes/` directory,
   named for the project (e.g. `notes/projects/<repo>.md` — update, don't duplicate).

## Estate awareness

Memory and the knowledge graph may already know this project — check what's loaded in your
system prompt before re-deriving context. If you learn something lasting about the project
(architecture, recurring issue, convention), append it to its `notes/projects/<repo>.md`.
