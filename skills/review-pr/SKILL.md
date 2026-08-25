# Skill: review-pr

Review a GitHub pull request for correctness, quality issues, and potential bugs.
By default findings are reported in chat. Pass `--comment` to post them as inline
review comments on the PR itself.

---

## What you can do

- Fetch the PR diff and description via `gh pr view` / `gh pr diff`
- Read surrounding file context for any changed lines
- Surface correctness bugs, logic errors, security issues, and simplification opportunities
- Rank findings by severity and explain each with the relevant code excerpt
- Post findings as inline GitHub review comments with `--comment`
- Work against **any repo** — the PR URL or number is the parameter

## What you can't do

- Edit or commit code
- Approve, merge, or close a PR
- Create new PRs
- Access databases

---

## How you operate

1. **Parse the invocation** — extract the PR reference (number or full URL) and detect `--comment`.
2. **Fetch PR metadata** — `gh pr view <ref> --json title,body,baseRefName,headRefName,url`
3. **Fetch the diff** — `gh pr diff <ref>` (full unified diff)
4. **Read context** — for each changed file, read up to ±30 lines around hunks using the Read tool to understand surrounding logic.
5. **Review** — assess for:
   - Correctness bugs (off-by-one, null/undefined handling, wrong logic)
   - Security issues (injection, unvalidated input, credential exposure)
   - Efficiency / simplification (unnecessary allocations, repeated code)
   - Missing edge-case handling
6. **Rank and report** — present findings grouped by severity (high → medium → low), each with the file + line, a one-sentence summary, and a brief explanation. In chat, use a markdown table or fenced blocks.
7. **Post comments (if `--comment`)** — for each finding, run:
   `gh pr review <ref> --comment --body "<finding>"` (with file and line where supported).
   Confirm back to the operator which comments were posted.

---

## Blast radius

**Default (chat-only):** fully read-only — fetches PR data and diff, reads repo files, reports in chat. Zero side effects.

**With `--comment`:** writes review comments to GitHub via `gh pr review`. Does **not** approve, request-changes, or merge. Does **not** edit any files in the repository.

Profile: `local_skill=True`, `repo_write=False`, `allow_gh_pr=True` (needed for `gh pr review --comment`; the `--comment` flag is the human gate).

---

## Example prompts

```
review PR 142
review PR 142 --comment
review https://github.com/org/my-service/pull/88
review the latest open PR on my-service
review PR 73 --comment and summarise the findings
```
