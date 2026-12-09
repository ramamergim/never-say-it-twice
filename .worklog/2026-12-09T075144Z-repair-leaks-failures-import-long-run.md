**Their words:**

Phase 3 gate passed, good work. Before failure learning, add these:

1. Verified instruction repair: when a rename is observed deterministically (mv / git mv of a path a rule references), update the rule's reference to the new path, record a revision event with the reason, and re-project. Keep [STALE] only for deletions or uncertain cases. Developer intent is unchanged; only the fact is repaired. Harness: rename → CLAUDE.md line now shows the new path, no stale flag, history keeps the old one.
2. Live secret-leak scenario: token in a prompt, a .env read, a command that prints a credential. Then scan EVERY file the plugin wrote (.projectdna/*, queue, logs, CLAUDE.md block, rules files) and the harness reports. Must find zero.
3. Confirm the extraction call has its own timeout under the hook timeout and falls back to the queue, and that the child claude -p does not load project CLAUDE.md or plugins.
4. Draft README now so ./check passes; polish later.

Then: failure learning, then importing existing CLAUDE.md/rules instructions, then a long multi-session scenario (8–10 sessions mixing decisions, supersession, a repeated correction, an expiry and a failure) checking that CLAUDE.md stays short, deduplicated and contradiction-free.

Report with real harness output.

**What I did:**

- Rename repair: an observed rename (mv / git mv in a session, or a rename staged in git) rewrites the rule's paths with a `rule_repaired` event that keeps the old text in history. Deletions and renames nobody saw get [STALE]. Harness `rename_repair` passed 11/11.
- Secret leaks: the sanitizer also redacts the literal values of secret-named keys in `.env*` files and in the environment. The `secret_leak` scenario plants five credentials, including a plain password and a forced trip through the queue. 7/7 checks passed, and 0 of 5 secrets were found in the plugin's files and in the report.
- Child call: a canary test showed the child loads no CLAUDE.md, while a control run without the flags does. I added `CLAUDE_CODE_DISABLE_CLAUDE_MDS` and `--disable-slash-commands`, capped the timeout at 50 s (the hook's is 60 s), and gave the queue drain a 90 s budget. Unit tests use a fake slow `claude`.
- README draft written. `./check` has no FAIL.
- Failure learning: a failed command paired with a related success in the same session becomes a verified command rule. My first fixture didn't discriminate: Claude found the answer without the plugin too. I made the failure one that only shows up when the command runs and added a no-plugin control. `failure_learning` passed 8/8.
- Import: hand-written CLAUDE.md and rules lines are imported. A change removes the written line; a restatement adds nothing. This exposed a bug (evidence that was already false when the rule was made); fixed. `existing_import` passed 6/6.
- Long run: 10 sessions on one project, 16/16. Its first run showed the model enforcing at once on "never"; I softened the wording so escalation is really tested.
- Last full run: one regression (pnpm reason dropped, 3 of 3 runs). I traced it to the child claude inheriting the parent session's CLAUDE* variables and gave the child a clean environment. Then all 10 scenarios passed (115/115), plus phrasings 17/17 three times.
- Commits: 13dae88, b35ff24, 10db21f, a53933a, 6737a39.

**Files changed:** solution/projectdna/{revalidate,rules,sanitize,learn,failures,existing}.py, solution/hooks/main.py, solution/tests/{test_revalidate,test_sanitize,test_child_call,test_failures,test_existing,test_learn_hooks}.py, harness/run.py, harness/results/*, README.md, .claude-plugin/marketplace.json, notes/challenge-brief.md

**Where it stands:** Done and committed. All 10 harness scenarios are green and all 95 unit tests pass. Next: README polish, demo video, and checking the open WARN in an old work-log entry, which can't be edited. Waiting for the user.
