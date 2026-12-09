# Phase 0 probe findings, then phase 1 (sanitizer, store, projection)

**Their words:**

[pasted: instructions to read BUILD_PLAN.md and do phase 0 only: read README/check/try-plugin and report deadline, run ./check, verify python3/node, make the plugin skeleton with a probe hook that logs only field names/types/lengths, test hook input shapes, which event a failing Bash command fires, claude -p from a hook with a PROJECTDNA_CHILD guard, and .claude/rules paths: loading; stop at the gate, show findings and plan changes, commit; about 12 lines]

 prove it passes. then start with next: Do the next phase in BUILD_PLAN.md. Write unit tests as you go, run the behavioral harness at the end, commit, log real results in the work log, then stop at the gate and report: what works, what fails, time used. If it fails a gate:

Fix only what blocks this gate. Don't start new features. Re-run the tests and harness.

**What I did:**

- Read BUILD_PLAN.md, README.md, ./check, ./try-plugin. Deadline is Wed 9 Dec 09:00 CET.
- Ran ./check at the start: 2 FAIL (empty solution/, README still the brief), 2 WARN (work log not committed, a personal path in the earlier entry).
- Found python3 3.9.6 and node 26; chose Python stdlib with 3.8-compatible syntax, as the plan says.
- Wrote a probe hook (now in dev/probe.py) that logged only field names, types and lengths to /tmp, and ran it through ./try-plugin with `-p`. Real results:
  - A failing Bash command (`ls` on a missing folder) fires PostToolUseFailure with an `error` string starting `Exit code 1` and an `is_interrupt` flag; a successful one fires PostToolUse with stdout/stderr.
  - `claude -p --model haiku` from inside a UserPromptSubmit hook with PROJECTDNA_CHILD=1: exit 0, correct reply, 3.6 s.
  - A `.claude/rules/*.md` file with `paths:` frontmatter loaded only after Claude read a matching file (marker line appeared for src/a.js, not for docs/x.md). InstructionsLoaded fired with load_reason path_glob_match.
  - My first two runs showed nothing loading at all. The debug log showed Claude Code refuses to load CLAUDE.md/rules from a folder laid out like a session scratchpad, where I had put the fixture. Moving it to a mktemp folder fixed it.
  - The first "run false" try did not fail because the model wrapped the command; harness prompts must pin exact commands.
- Wrote findings and the plan changes they imply to notes/phase0-findings.md, moved the probe out of solution/, committed phase 0 (7e1e857).
- Phase 1: wrote solution/projectdna/ sanitize.py, conditions.py (atom validation + evidence keys), rules.py (rule records, event reducer, reverse dependency index, scope matching), store.py (events.jsonl, atomic state.json, mkdir lock with stale timeout, idempotent queue, secret heal), project.py (CLAUDE.md managed block, .claude/rules/projectdna-*.md files).
- Wrote 37 unit tests (solution/tests/run): all pass. They cover secret shapes, idempotent redaction, concurrent commits (4 threads x 10, no lost events), stale lock, torn event line, planted secret healed, supersede retiring the guard, stale flag, duplicates projected once, text outside the managed block kept byte for byte, foreign rules files untouched.
- ./check's own secret scan flagged a URL-with-credentials example in my sanitizer comment and test; I rewrote both so no literal matches.
- The behavioral harness does not exist yet: it is the next phase (1.5) in the plan, so I could not run it.

**Files changed:** .gitignore, solution/.claude-plugin/plugin.json, dev/probe.py, dev/probe-hooks.json, notes/phase0-findings.md, solution/projectdna/{__init__,sanitize,conditions,rules,store,project}.py, solution/tests/{_helpers,test_sanitize,test_rules,test_store,test_project}.py, solution/tests/run

**Where it stands:** Phase 1 gate (tests pass) is met. ./check has 1 FAIL left (README, planned for the README phase). No hooks are wired yet, so nothing runs in a real session. Waiting for them before phase 1.5 (behavioral harness).
