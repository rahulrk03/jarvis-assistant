# memory/ — persistent personal context for the assistant skill

Everything here is concatenated into the `assistant` skill's system prompt at the start of every
run (see `runner/skills_loader.load_memory`). Because each run is stateless, this directory is how
Jarvis "remembers" you across sessions.

## Convention

- `MEMORY.md` — the index. One short line per fact/file. Loaded first, every run.
- `*.md` — one file per durable topic (who you are, a project, a standing preference). Keep each
  small and focused.

Edit these by hand, or just tell the assistant to remember something and let it write here (note:
in the default `assistant` profile, writes land in the *workspace* `notes/` dir, not here — this
`memory/` dir is committed to the repo and is the curated, long-lived context).

Keep it true and current: delete facts that go stale, don't record secrets (no passwords/tokens).
