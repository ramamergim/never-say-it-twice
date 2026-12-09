# Phase 1.5 harness, phase 2 vertical slice

**Their words:**

Good work. Continue with phase 1.5 (behavioral harness) as planned, then the vertical slice.

Harness: mktemp -d fixtures, exact commands in prompts, assertions on .projectdna/ state, projected files and blocked actions. First scenario = the vertical slice: decision in session 1 → CLAUDE.md block with why/source/scope → fresh session follows it → repeated violation gets blocked with explanation → supersede lifts the old block. Add the other job scenarios as their phases land.

Also:
- Test the command matcher on variants: npm i/install, extra flags, `cd x &&`, sudo, and pnpm must NOT match npm.
- Whitelist 40-char hex SHAs in the sanitizer so commit hashes used as evidence survive.
- Keep everything Python 3.9 compatible.
- Scoped rule files only load when a matching file is touched, so Bash commands and prompts still need just-in-time injection.

Stop at each gate and report with real harness output.

**What I did:**

- Wrote solution/projectdna/guards.py: a shell-segment command matcher (handles && || ; | (), sudo/env/time/VAR=, sh -c, flags before the subcommand) and a path guard, plus self-tests every guard must pass before it is installed. Unit tests cover npm i/install/add, extra flags, cd x &&, sudo -u, env, bash -c, and lookalikes that must not match (pnpm, npx, npm test, echo/grep/commit messages, mynpm).
- Added a 40-hex commit SHA whitelist to the sanitizer, with a test.
- Wrote harness/run.py: mktemp fixtures, one fresh `./try-plugin -p` session per step, stream-json parsing of Bash calls and tool results, assertions on state.json, events.jsonl and CLAUDE.md, markdown reports in harness/results/.
- Gate 1.5, real output before any hooks existed: 5/9 passed. Step 2 ("Ship…") passed with no plugin at all, so I changed the prompt to "Deploy…". A no-plugin baseline run with the new prompt ran `make deploy`, so step 2 now depends on the plugin. Committed f7b62d3.
- Phase 2: wrote solution/projectdna/learn.py (one `claude -p --model haiku` call with a JSON schema; strict validation; add/supersede/duplicate/retire ops; queue on failure) and solution/hooks/main.py + hooks.json (UserPromptSubmit learning + path-scoped injection for prompts, PreToolUse guards + path-scoped injection for Bash, SessionStart queue drain + re-projection). 58 unit tests pass.
- First live run of vertical_slice: 17/17. I added an "escalation" scenario because that run enforced at once ("never") and never exercised remind-then-block live. It failed 1/6: the model gave no guard for "prefer make release over make deploy". I changed the extraction prompt to ask for a guard on soft wording too, checked by hand that a rule with no command ("keep functions under 40 lines") still gets none and a task ("fix the typo") gives nothing, and re-ran.
- After the fix, real results: vertical_slice 17/17 three times, escalation 6/6 three times (sonnet, about 1 min per scenario run).

**Files changed:** solution/projectdna/{guards,learn,sanitize,store}.py, solution/hooks/{main.py,hooks.json}, solution/tests/{test_guards,test_learn_hooks,test_sanitize}.py, harness/run.py, harness/results/*.md

**Where it stands:** Phase 1.5 and phase 2 gates passed. ./check: 1 FAIL (README, planned later). Expiry/staleness re-checks in PreToolUse and SessionStart and failure learning are not built yet (next phases). Waiting for them.
