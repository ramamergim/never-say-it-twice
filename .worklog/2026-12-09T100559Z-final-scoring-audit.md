**Their words:**

[pasted: a request for a targeted final scoring audit of ProjectDNA. Seven suspected issues from a static review: three P0 (scoped command guards, guards for hand-written instructions, a scope-isolation scenario) and four P1 (expiry caching, wider secret tests, projection dedup across scopes, the long-run compound-command failure). Verify each before changing anything, write regression tests, run fresh-session scenarios and ./check, don't fabricate; about 30 lines]

**What I did:**

- I checked each issue against the code. Confirmed: command guards ignored scope (1); written restrictions had no guard (2); `_expired` cached per session and counted any revalidation note, a stale mark included, as an expiry (4); `.env` loading covered only root files, values of 6+ characters, single lines and secret-like names (5); projection dedup keyed on text only (6).
- Fixes:
  - Scoped command guards: applied only where the command runs (cwd, `cd`, `-C`/`--prefix`, path args).
  - Written restrictions: deterministic advisory guards, none for conditional lines.
  - Expiry: re-checked every time, and only a real retirement counts.
  - Secrets: wider `.env` loading.
  - Projection: dedup per (text, scope).
- The new `scope_isolation` scenario found two more real bugs, and I fixed both:
  - The guard self-test ignored scope, so a correct out-of-scope allow example dropped the guard.
  - A scoped rule didn't reach Claude when the prompt named the folder without a slash, or when Bash ran in it.
- Issue 7 (`;` hiding a failure): not fixed. There is no reliable failure signal without rewriting the user's commands. It stays in Limitations.
- 13 new regression tests in `solution/tests/test_audit.py`. 112 pass, three times in a row.
- Full harness run (fresh Claude Code sessions): 117/118. The miss is in `phrasings`: the extraction model left `Why:` empty for the pnpm rule. I left that code unchanged. Reported in the README.
- I kept only the final run's reports, updated the README, and committed 1e2dedf (no push).
- ./check: no FAIL, 2 WARN, both about the work log.

**Files changed:** README.md, harness/run.py, harness/results/ (old reports replaced by the final run), solution/hooks/main.py, solution/projectdna/{existing,guards,learn,project,sanitize}.py, solution/tests/test_audit.py

**Where it stands:** Done and committed locally; not pushed, waiting for the user's OK to push.
