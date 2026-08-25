# Onboarding your repos

Jarvis is most useful once it knows your projects — the **estate**. Every repo you register
is picked up by:

| Feature | What it does with your repos |
|---|---|
| **Estate sweep** (daily) | Repo health in the morning brief: uncommitted work, stale branches, open/stale PRs |
| **Night shift** (nightly) | Assesses a rotating subset and queues small, safe fix PRs for your review |
| **`repo-assistant`** | "Look at my-service and explain the auth flow" — read-only investigation, any registered repo |
| **`repo-engineer`** | "Fix the flaky retry in my-service" — changes code in an **isolated clone**, opens a PR |
| **Ticket watcher** | A new Jira ticket in a mapped project gets its draft implementation plan written *inside the right repo* |
| **Taste profile** | Learns your code style from your commits across the estate |

Registering a repo never gives Jarvis write access to your working copy: reads happen in
place, writes always happen in a throwaway clone and come back as a pull request.

## 1. The registry: `projects.json`

Create `projects.json` at the repo root (or point `JARVIS_PROJECTS_FILE` elsewhere):

```json
{
  "projects": [
    {"name": "my-service",  "path": "~/code/my-service",  "jira": "PROJ"},
    {"name": "my-website",  "path": "~/code/my-website"},
    {"name": "infra",       "path": "~/work/infra",       "notes": "terraform — be careful"}
  ]
}
```

Fields per project:

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | Short handle used in chat ("check **infra**") and in mission titles |
| `path` | yes | Local checkout (`~` ok). Used for read-only work and as the clone source for write work |
| `jira` | no | Jira **project key** (the `PROJ` in `PROJ-123`) — routes ticket-watcher drafts into this repo |
| `notes` | no | Free text shown to the agent when it works here |

Restart the bridge after editing. Verify with `curl -s localhost:8000/api/estate`.

### Don't hand-type it — discover

Jarvis can draft the registry by scanning your usual project roots for git repos:

```bash
# dry-run: see what it found
curl -s -X POST localhost:8000/api/estate/discover
# happy? write projects.json
curl -s -X POST localhost:8000/api/estate/discover -H 'Content-Type: application/json' -d '{"save": true}'
```

Scans `~/Developer`, `~/Projects`, `~/code`, `~/work` by default (override with
`JARVIS_PROJECT_ROOTS`, colon-separated). The dry-run returns the draft; `save: true`
writes `projects.json` for you to prune.

### Or let Claude do it

Open Claude Code in this repo and say **"onboard my repos"** — `CLAUDE.md` teaches it the
whole flow (discover, confirm each entry with you, wire Jira keys, verify the API).

## 2. Write access: how PRs get opened

`repo-engineer` (and the night shift) need to push branches:

- Authenticate `gh` (`gh auth login`) **or** set `GITHUB_TOKEN` in `.env`.
- Clones for write work resolve like this (first match wins):
  1. `<NAME>_LOCAL` env (e.g. `MY_SERVICE_LOCAL=~/code/my-service`) — clone from the local copy (fast, offline)
  2. `<NAME>_REPO` env — an explicit clone URL
  3. `https://github.com/<JARVIS_GITHUB_ORG>/<name>.git`
- For scheduler-dispatched tasks the registry `path` is used as the clone source directly,
  so most people need **no extra env at all**.

Headless PR-opening also requires the `open_pr` autonomy grant (one tap in the brief when
Jarvis asks, or pre-granted in the UI) — until then, night-shift work parks as an approval.

## 3. Jira mapping (optional but great)

With Atlassian creds in `.env` and `"jira": "PROJ"` on a project:

- Every ~2h the watcher checks your assigned tickets. First run only **baselines** the
  existing backlog (no surprise agent runs); from then on, each *new* ticket gets a queued
  draft: requirement reading, architecture sketch, ordered implementation plan grounded in
  the actual repo code, test plan, estimate — waiting in the morning brief.
- The daily standup draft composes yesterday/today/blockers from your real commits across
  the estate plus ticket states.

## 4. Multi-repo examples

**Two personal repos, no Jira:**
```json
{"projects": [
  {"name": "blog",   "path": "~/code/blog"},
  {"name": "dotfiles", "path": "~/dotfiles", "notes": "symlinked into $HOME — propose, don't push"}
]}
```

**Work setup — three services, two Jira projects:**
```json
{"projects": [
  {"name": "api",     "path": "~/work/api",     "jira": "API"},
  {"name": "web-app", "path": "~/work/web-app", "jira": "WEB"},
  {"name": "infra",   "path": "~/work/infra"}
]}
```
Tickets `API-…` draft inside `api`, `WEB-…` inside `web-app`; `infra` still gets swept and
is addressable in chat, but no tickets route to it.

## 5. Troubleshooting

- **Repo missing from the brief/sweep** — path typo or not a git checkout; check
  `curl -s localhost:8000/api/estate` and the bridge log.
- **Ticket drafts run without repo context** — the ticket's project key doesn't match any
  `"jira"` field (keys are matched case-insensitively on the part before the dash).
- **PRs fail to open** — `gh auth status`, or `GITHUB_TOKEN` scope (needs `repo`).
- **Night shift touches a repo you'd rather it didn't** — remove the entry, or veto its
  line in the morning agenda (the ✕ next to "Today I intend to").
