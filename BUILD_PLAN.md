# ProjectDNA — Build Plan

Read this whole file before writing code. It replaces any earlier architecture documents.

## Situation

- Hackathon "Never Say It Twice". Plugin lives in `solution/`.
- Scored on six jobs: (1) remember decisions with who/when/why, (2) end rules when their condition is met + flag stale ones, (3) apply rules only where they belong, (4) learn from failures, (5) keep instructions clean (replace, don't append; no duplicates), (6) block a rule that keeps getting broken.
- Extensions add no points; they only break ties. A plugin that persists a secret scores 0.
- Evaluation: unseen project, organizers' account, three tries per scenario, then a longer project. The person accepts every CLAUDE.md change the plugin proposes. A model reads what the plugin kept and checks it says why, where it came from, and where it applies.
- `./try-plugin <dir>` runs the plugin on another project with no personal config. `./check` validates the repo.

## Hard rules

- Plain, readable code. No dependencies, no build step. Python 3 standard library (verify `python3` exists first; if the starter kit implies Node, use Node with no deps instead).
- The only network call is `claude -p` (headless Claude Code, the user's own login). Document it in the README.
- Never persist raw transcripts, raw tool output, or env values. Sanitize BEFORE every model call and BEFORE every write, including logs, queues and temp files.
- Commit after every working step. Never squash, rebase or force-push. Keep `.worklog/` and the Work log section of the root CLAUDE.md unchanged.
- Do not fabricate test results. Record real outcomes in the work log.
- Do not hardcode scenario commands, package managers, filenames or answers.

## Architecture (small but real)

**Storage** — in the target project, `.projectdna/`:
- `events.jsonl` — append-only, sanitized events with stable ids. This is the history and provenance.
- `state.json` — materialized current state, rebuilt from events. Written atomically (tmp + rename) under a lock (`mkdir`-based lock with stale-lock timeout).
- `queue.jsonl` — sanitized pending learning candidates that failed to process; drained on SessionStart. Idempotent by candidate id.
- `state.json` also holds a **reverse dependency index** `deps: {evidence_key → [rule ids]}` where an evidence key is a normalized path, git tag pattern, package script name or config field. One repository change → look up every dependent rule → re-evaluate only those (dependency propagation).
- Typed references between rules: `supersedes`, `superseded_by`, `derived_from` (e.g. a resolution derived from a failure), `conflicts_with` (with an existing project instruction).

**Rule record** (fields): `id, instruction, rationale, source{author, kind: explicit_user|accepted_proposal|verified_outcome|inferred, session, at}, scope{paths[], global}, expires_when{condition}|null, evidence[atoms], guard{type, config, mode: advisory|enforce, tests}|null, status: active|stale|retired|superseded, superseded_by, stats{delivered, complied, attempts, blocked, corrections}`.
`kind` also includes `existing_instruction` for rules imported read-only from pre-existing CLAUDE.md / `.claude/rules` (see SessionStart). Behavioral counters: `delivered` = rule injected or matched an opportunity; `complied` = an opportunity where the agent used the allowed alternative without being blocked (a block is never counted as compliance); `corrections` = the developer had to correct the agent on this rule.
Never invent missing rationale or author — leave it empty and say "not stated".

**Event types** (keep to these): `rule_added, rule_superseded, rule_retired, rule_marked_stale, rule_revalidated, rule_repeated, violation_attempted, violation_blocked, guard_escalated, failure_observed, resolution_verified`.

**Conditions/evidence** (closed set, three-valued TRUE/FALSE/UNKNOWN; UNKNOWN never retires): `git_tag_exists(pattern)`, `file_exists(path)`, `file_missing(path)`, `json_field_matches(file, field, pattern)`, `package_script_exists(name)` (package.json, Makefile targets, etc. where cheap), `date_after(iso)`. Expiry conditions (normative) are separate from evidence (descriptive). Missing evidence → `stale` + flagged, not silently deleted.

**Guards** (closed set, declarative, no generated code): `command` (executable + optional subcommands incl. aliases, e.g. `install|i|add`), `path_protect` (globs for Edit/Write/MultiEdit/NotebookEdit). Optional `alternative` text. On compile, generate a few should-block / should-allow examples and run them; reject the guard if any fail.

## Hooks

Every hook: exit 0 immediately if env `PROJECTDNA_CHILD=1` (recursion guard for the nested `claude -p`). Wrap everything in try/except; on any internal error, allow the action and log a sanitized error. Never crash Claude Code.

1. **UserPromptSubmit (synchronous learning — same-session + durable).** Take the prompt plus a short sanitized excerpt of the last assistant message from `transcript_path` (so "yes, do that" accepts a proposal). Run one `claude -p --model haiku` call (timeout ~20s) with: the text, the compact list of active rules (id + instruction + scope), and a strict JSON schema. Model returns zero or more candidates: `{op: add|supersede|duplicate|none, target_id?, is_correction, instruction, rationale, author_kind, scope_paths, expires_when, evidence, guard?, enforce_immediately}`. Validate strictly; drop anything invalid. Apply ops:
   - `supersede` → retire the old rule AND its guard now (same session), add the new one.
   - `duplicate` with `is_correction` → `rule_repeated`; if the rule has a guard, escalate to `enforce`. A duplicate that is not a correction is a no-op.
   - `enforce_immediately` only honored when author_kind = explicit_user AND the guard passed its tests.
   If the model call fails or times out, append the sanitized candidate text to `queue.jsonl` and continue. No keyword prefilter — but skip empty prompts and slash commands.
   **Task-intent scoping:** after learning, inject (`additionalContext`) active rules whose scope matches paths, directories or areas named in the prompt. Global rules are already in CLAUDE.md, so don't repeat them.
2. **PreToolUse (Bash, edit tools, and Read/Grep/Glob for scoping only; deterministic, no model calls, fast).**
   - Bash: split on `&& || ; |`, strip `sudo`, `env X=Y`, `time`, leading `cd x &&`; tokenize with shlex. Match command guards. Do not match substrings (`pnpm` must not match `npm`; `echo npm install` must not match).
   - Edit tools: match `path_protect` guards against the file path relative to project root.
   - Before matching, re-check any `expires_when` on that guard (cached per session); if TRUE, retire and allow.
   - `enforce` → deny via `hookSpecificOutput.permissionDecision: "deny"` with a reason that states: blocked action, rule, why, source (who/when), alternative. Event `violation_blocked`.
   - `advisory` → allow, add `additionalContext` reminder, event `violation_attempted`; on the 2nd attempt, escalate to enforce and deny.
   - Never return `allow` to bypass Claude Code's own permission prompts — return nothing when no rule applies.
   - **Scoped delivery (job 3):** for edit tools, Read/Grep/Glob, and Bash commands whose path arguments or cwd fall in a scope, inject (as `additionalContext`) only active rules whose `scope.paths` match. Inject each rule at most once per session per scope to keep context small. Also inject a verified resolution if the Bash command matches a known failing signature. Reads are never blocked.
3. **PostToolUse / PostToolUseFailure.** **Dependency propagation:** after Edit/Write and Bash commands that change the repo (`mv`, `rm`, `git mv`, `git tag`, `git checkout`, package-manager adds/removes, or any command — then compare a cheap snapshot of indexed evidence keys), look up affected rules in `deps` and re-evaluate only those. A changed fact marks the rule `stale` with the reason ("scripts/test.sh was renamed"); it does NOT retire a developer policy — intent stays until the developer or an expiry condition says otherwise. **Failure learning (Bash):** first verify with a logging hook which event a non-zero exit fires and where the exit code/output appears. Record failures as sanitized signatures (executable + subcommand + args shape + cwd), ignoring transient ones (network, timeout, rate limit, DNS). When a later command with the same intent (same executable family or same target) succeeds in the same session, emit `resolution_verified` with evidence atoms (e.g. the script/task exists) and project it.
4. **SessionStart.** Read existing CLAUDE.md (outside the managed block) and `.claude/rules/*.md` that the plugin didn't write; import their restrictions read-only as `existing_instruction` rules so extraction can detect duplicates and conflicts against them. Never edit those files; surface conflicts in the session context and propose the fix inside the managed block. Drain `queue.jsonl` (synchronously). Evaluate all expiry conditions and evidence; retire/stale accordingly. Re-project files. Emit a short `additionalContext` only for changes (e.g. "Retired: X — tag v2.4 now exists", "Stale: Y — scripts/foo.sh no longer exists; ask before relying on it").
5. **Stop** — none needed for learning. **SessionEnd** — none (1.5s budget).

## Projection (write this FIRST — it is what gets judged)

- Root `CLAUDE.md`: a managed block between `<!-- projectdna:start -->` / `<!-- projectdna:end -->`. Never touch text outside it. Only global rules here, one bullet each, e.g.:
  `- Use pnpm, not npm, for dependencies. Why: lockfile is pnpm. Source: developer, 2026-12-09. Applies: whole repo.`
  Plus optional "Expires when: tag v2.4 exists." Plus a short "Verified commands" list from failure learning.
- Scoped rules: verify whether this Claude Code version supports `.claude/rules/*.md` with `paths:` frontmatter (write a 2-minute test). If yes, write `.claude/rules/projectdna-<slug>.md`; if not, rely on PreToolUse injection only. Same per-rule format.
- Retired/superseded rules never appear in projections; they stay in `events.jsonl`.
- Projection is fully regenerated from `state.json` each time (idempotent; recovers from interrupted writes).

## Sanitizer

Regexes for: AWS keys, GitHub/GitLab tokens, `sk-`-style API keys, Slack tokens, JWTs, PEM private keys, `Authorization:`/`Bearer`, `password=`/`passwd`, credentials in URLs, `NAME=value` where NAME contains KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL, long high-entropy strings. Replace with `[REDACTED]`. After every write, scan all files under `.projectdna/` and the managed blocks; if anything matches, redact and rebuild state from redacted events.

## Phases

| Step | Phase | Gate to pass before moving on |
|---|---|---|
| 0 | Run `./check` once. Plugin skeleton + probe hook that records only field names, types and lengths (never raw values) to `/tmp`; confirm hook inputs, Bash failure event, `claude -p` works from a hook, rules-file support | Notes in work log |
| 1 | Sanitizer FIRST, then store, lock, dependency index, projection writer + unit tests | Tests pass |
| 1.5 | **Behavioral harness:** fixture repos + a script that runs scripted multi-session scenarios through `./try-plugin` (`-p` mode) and asserts on `.projectdna/` state, projected files and blocked actions. Re-run it at the end of every later phase and log results | Harness runs (failing is fine) |
| 2 | **Vertical slice:** prompt with a decision → extraction → events → CLAUDE.md block → fresh session sees it → violation → escalation → block → supersede retires guard | Works via `./try-plugin` on a fixture repo |
| 3 | Conditions + evidence + SessionStart revalidation (expiry and staleness); scoped injection | Fixture: tag created → rule retired; script renamed → stale; UNKNOWN → stays |
| 4 | Failure → resolution learning | Fixture: wrong test cmd fails, right one succeeds, fresh session uses right one |
| 5 | E2E runs: 2 fixture projects (different stacks), each job 3×, fresh sessions; planted-secret leak test; fix the worst failures | Results recorded honestly |
| 6 | **Feature freeze.** | |
| 7 | README (what it does, how to install, what it writes and where, the `claude -p` call, limitations), `./check`, demo video ≤3 min | `./check` has no FAILs |

## Explicitly deferred (mention in README as roadmap, not as features)

InstructionsLoaded observability, multi-step delivery ladder, time-machine UI, offline counterfactual harness, rollback commands, generated skills.

If the core passes repeated harness runs before the feature freeze, add extensions in this order (highest value first):
1. Delivery escalation from counters: a rule with `corrections ≥ 1` or repeated advisory attempts moves from file-only to just-in-time injection, then to an enforced guard if it has one.
2. `/projectdna:history <rule>` — read-only print of a rule's events (origin, corrections, evidence changes, supersession).
3. `/projectdna:health` — active / stale / conflicting / unverified rules and counter totals.
