# The skill system

A **skill** is one capability Jarvis can exercise, defined by two things:

1. **`skills/<name>/SKILL.md`** — the instructions (what to do, how to behave, examples).
   Written in plain Markdown; loaded into the agent's system prompt when the skill runs.
2. **A `Profile`** in `runner/profiles.py` — the *execution envelope*: what the skill may
   touch. The shared runner reads the Profile and configures the SDK plus the permission
   gate from it. The model never grants itself capabilities; the Profile does.

The web UI's autorouter picks a skill per message using the keyword metadata in
`runner/server.py` (`SKILLS`), a knowledge-graph hint, and (optionally) a small-model
classifier. You can always pin a skill manually with `/` in the composer.

## Adding a skill

### The conversational way

Switch to **skill-builder** and describe the capability. It interviews you, then drafts
`SKILL.md` + a Profile snippet into your workspace for review. Nothing goes live until you
copy the draft into the repo — human review is the gate.

### By hand

1. Create `skills/my-skill/SKILL.md`:

```markdown
# My skill

One paragraph on what this skill is for.

## How to behave
- Concrete instructions, constraints, tone.
- What NOT to do (the permission gate enforces the hard limits regardless).

## Example prompts
- "..."
```

2. Register a Profile in `runner/profiles.py`:

```python
"my-skill": Profile(
    name="my-skill",
    local_skill=True,        # SKILL.md lives in THIS repo's skills/ dir
    load_memory=True,        # prepend persistent memory to the system prompt
    repo_write=False,        # may it Edit/Write files? (workspace-confined by the gate)
    allow_git=False,
    allow_gh_pr=False,
    max_budget_usd=3.0,      # per-run cost ceiling for this skill
),
```

3. (Optional) Add an entry to `SKILLS` in `runner/server.py` with `keywords` so the
   autorouter can pick it, and a one-line `desc` for the UI's skill ring.

That's it — restart the bridge and the skill is live.

## Profile safety fields

| Field | Meaning |
|---|---|
| `local_skill` | Load `SKILL.md` from this repo (vs. cloning a target repo) |
| `load_memory` | Prepend `memory/*.md` so the skill knows you |
| `repo_write` | May create/edit files (always confined to `write_root` by the gate) |
| `allow_git` / `allow_gh_pr` | May commit / open PRs (PR = the human gate) |
| `repo` | Named target repo — resolves clone URL from `<PREFIX>_REPO` env or `JARVIS_GITHUB_ORG` |
| `db_target` / `db_writes` | Optional gated-DB layer: `demo` or `prod-replica`; writes `deny` or `gated-apply` |
| `require_replica_guard` / `require_demo_host_guard` | Pin DB connections to an expected host |
| `full_gate` | Route EVERY tool through the permission callback (needed to hard-deny destructive commands) |
| `max_budget_usd` / `max_turns_override` / `idle_timeout_s` | Per-skill run governors |
| `companions` | Extra docs from the target repo to load alongside SKILL.md |

## Repo-targeting skills

A skill that works on a codebase (like `repo-engineer`) never touches your working copy:
the scheduler hands it an **isolated clone** on a fresh branch, and the change comes back
as a **pull request**. Configure targets:

- **Default repo**: `JARVIS_DEFAULT_REPO` (clone URL) / `JARVIS_DEFAULT_REF` /
  `JARVIS_DEFAULT_LOCAL` (a local working copy to read instead of cloning).
- **Named repos**: set `repo="my-service"` on the Profile, then `MY_SERVICE_REPO` /
  `MY_SERVICE_REF` / `MY_SERVICE_LOCAL` env (defaults to `github.com/<JARVIS_GITHUB_ORG>/my-service`).
- **The estate**: `projects.json` (see `projects.json.example`) registers the projects that
  `repo-assistant` / `repo-engineer` / the night shift may be pointed at, and maps Jira
  project keys to repos for the ticket watcher.

## The DB layer (optional)

The registry ships no database skills, but the gate supports them: give a skill
`db_target="prod-replica"` + `db_writes="deny"` and every SQL write is mechanically blocked
(plus `PGOPTIONS` forces the session read-only); `db_target="demo"` + `db_writes="gated-apply"`
allows writes only in an approved apply run with a backup first. Host guards pin connections
to the endpoint you configure (`JARVIS_REPLICA_DB_HOST`, `JARVIS_DEMO_DB_HOST`).
