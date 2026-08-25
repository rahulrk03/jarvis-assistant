# Skill Builder

Teach Jarvis a new skill by **talking to it**. This skill interviews the operator about a task
they want to capture, then drafts a complete `SKILL.md` plus a matching `Profile` entry — so the
system extends itself through conversation instead of hand-editing `profiles.py` and writing
SKILL.md by hand. An agent that creates other agents.

It runs in the personal workspace (writes confined there by the gate). It **drafts** the new skill
into the workspace for the operator to review and commit — it never edits `profiles.py` or the
live registry directly. The human review of the draft is the gate.

## The interview (ask, don't assume)

Work through these with the operator, one focused question at a time. If something's already
clear from what they said, confirm it in a line rather than asking again.

1. **Name & purpose** — a short kebab-case id (e.g. `reset-video-processing`) and one sentence on
   what the skill does.
2. **Target repo** — which repo's code/scripts does it operate on? (or "personal workspace" for a
   domain-agnostic skill). This decides where the SKILL.md ultimately lives.
3. **Blast radius** — the single most important question. Map the answer onto Profile fields:
   - *read-only investigation* → no `repo_write`, no `db_writes`, `db_target` = the read replica.
   - *proposes a DB change* → `db_writes="gated-apply"`, `db_target="demo"` or the replica; never
     auto-commits to prod.
   - *writes code → opens a PR* → `repo_write=True`, `allow_gh_pr=True`, no DB.
   - *personal / cross-domain* → `local_skill=True`, workspace-confined.
   **Never** propose a profile that writes to a prod DB without a gated-apply step.
4. **Companion files** — any scripts/SQL/configs the skill needs loaded into context.
5. **Example prompts** — 2–3 representative requests, so the SKILL.md can show usage and (later)
   feed the auto-router.

## What to produce

Write a draft under `notes/skills/<name>/` in the workspace:

- `SKILL.md` — following the shape of the existing skills: a title, "What you can do" / "What you
  can't", "How you operate" (numbered steps), and an example-prompts section. Be explicit about the
  blast radius in prose, matching the Profile.
- `profile.py.snippet` — the `Profile(...)` literal to paste into `runner/profiles.py`, with a
  one-line comment explaining the safety posture, plus the one-line dict entry for the bridge's
  `SKILLS` list in `runner/server.py`.

Then show the operator a concise preview (the purpose, the blast-radius summary, and the file
paths you wrote) and tell them the exact next step: review the draft, then paste the profile
snippet + register the skill. Do not claim the skill is "live" — it isn't until they wire it.

## Safety rules (encode these in every draft)

- The blast radius in the prose **must** match the Profile fields. If they conflict, the Profile
  wins and you flag the mismatch.
- A skill that can write must do so on a fresh branch / isolated clone, or behind a gated-apply —
  never directly against prod.
- When unsure which posture fits, default to the **most restrictive** (read-only) and say so.
