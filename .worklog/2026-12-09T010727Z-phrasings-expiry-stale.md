# Phrasing variants, reason said once, phase 3 (expiry, stale, propagation)

**Their words:**

Gate passed, nice work. Corrections:
- Guard against overfitting: add harness variants with different phrasings and tools (e.g. "use pnpm instead of npm", "we run tests with uv run pytest", "please stop using git push --force", and an indirect decision accepted with "yes, do that" after Claude proposes something). Confirm rules with no command still get no guard.
- Projection: don't repeat the reason inside the instruction text and again after "Why:". Instruction states the rule; Why states the reason, once.

Then continue with the next phase: expiry conditions, stale detection and dependency propagation. Harness scenarios: release tag created → rule retired; script renamed → rule marked stale with reason (policy not deleted); condition UNKNOWN → rule stays active. Report with real harness output.

**What I did:**

- Saw that "stop using git push --force" would have become a guard on every git push, so I added flag matching to command guards (--force, --force=x, -f inside -fu; --force-with-lease and plain push allowed), with tests.
- Reason said once: the extraction prompt now keeps the reason out of the instruction, rules.strip_reason drops clauses that restate the rationale, and a grounded fallback (reason_quote) is used only if the developer's exact words appear in the message.
- Added harness scenario "phrasings" (pnpm/npm, uv run pytest, git push --force, a no-command rule, a proposal accepted with "yes, do that" via --continue). First run 16/16, but I saw the pnpm reason left inside the instruction with "Why: not stated", tightened the check, and fixed the prompt. Then 1 of 3 full rounds dropped that reason. Direct calls showed haiku caught it only 1 of 3 times; sonnet caught it 3 of 3 at 2-4.6 s, so I switched the extraction default to sonnet (PROJECTDNA_MODEL overrides). After that, phrasings passed 17/17 three times.
- Phase 3: three-valued condition evaluation (conditions.py), revalidate.py (expiry TRUE retires; evidence FALSE marks stale with the reason, including "renamed to" from mv/git mv; evidence TRUE again revalidates; UNKNOWN does nothing), SessionStart revalidation, PostToolUse/PostToolUseFailure propagation through a snapshot of indexed evidence keys looked up in the dependency index, and an expiry re-check in PreToolUse before a guard fires. 73 unit tests pass.
- Harness scenarios expiry_tag, stale_script, unknown_stays: 9/9, 8/8, 3/3 on the first run and in 3 rounds total. Last full run of all six scenarios: 17/17, 6/6, 17/17, 9/9, 8/8, 3/3.

**Files changed:** solution/projectdna/{guards,rules,learn,conditions,revalidate}.py, solution/hooks/{main.py,hooks.json}, solution/tests/{test_guards,test_rules,test_learn_hooks,test_revalidate}.py, harness/run.py, harness/results/*.md

**Where it stands:** Phase 3 gate passed. ./check: 1 FAIL (README, planned later). Next: failure → resolution learning, then SessionStart import of existing CLAUDE.md rules. Waiting for them.
