# ProjectDNA: never say it twice

A Claude Code plugin that gives Claude a project memory. When you settle something in passing ("use pnpm, not npm,
the lockfile is pnpm-lock.yaml"), ProjectDNA records **what** was agreed, **why**, **who** said it and **when**. It
writes the rule where Claude will read it next session, ends it when its condition is met, and repairs or flags it
when the code moves. If the rule keeps getting broken, it stops the action instead of repeating the reminder.

Plugin name: `projectdna` (marketplace `projectdna`, repo `ramamergim/project-dna`). Code: `solution/`. Plain Python 3.9+ with only the standard library, no dependencies.

## Install

In a terminal, from the project you want it in:

```
claude plugin install projectdna --marketplace ramamergim/project-dna --scope project
```

Or inside Claude Code:

```
/plugin marketplace add ramamergim/project-dna
/plugin install projectdna@projectdna
```

Then start `claude` in the project. It needs no setup: it starts learning from the first prompt.

- **Requirements:** `python3` (3.9 or newer) and the `claude` CLI, logged in.
- **Try it without installing:** from a clone of this repo, `./try-plugin ~/some-project`.
- **Remove it:**

  ```
  claude plugin uninstall projectdna@projectdna --scope project
  claude plugin marketplace remove projectdna
  ```

The terminal command was verified on 2026-12-09:
- `GIT_TERMINAL_PROMPT=0 git clone https://github.com/ramamergim/project-dna.git` works anonymously, with no
  credentials.
- On a fresh temp project, the install command above added marketplace `projectdna` and installed
  `projectdna@projectdna`.
- A session there learned a decision into `CLAUDE.md`, reminded on the first `make deploy` and blocked the second.
- `/projectdna:health` listed the rule as enforcing.

## What it does (the six jobs)

| Job | How ProjectDNA does it |
|---|---|
| Remember what was agreed, and why | On every prompt, one small `claude -p` call reads your message and Claude's last reply and pulls out decisions: what to do, the reason, whether you said it or accepted a proposal ("yes, do that"), where it applies, when it ends. Each becomes a rule with its source (author from `git config user.name`, session, date). The reason is kept only if you gave one, never invented. |
| Know when a rule stops applying | A rule can carry an end condition (a git tag like `v2.4*` exists, a file appears or goes, a date passes) and evidence (the script it names exists, the `package.json` field still matches). Conditions are checked at session start, after every command or edit that touches what they depend on (a reverse dependency index, so only affected rules are re-checked), and again before a block fires. A met condition retires the rule. If the result is *unknown* (no git, no manifest), nothing changes. |
| …and when the code moved | If Claude renames a file a rule refers to (`mv` / `git mv`, or a rename staged in git), the rule's path is **repaired** to the new one, with a revision event that keeps the old text. If a file is deleted, or the change wasn't seen happening, the rule is kept but flagged `[STALE: scripts/test.sh no longer exists. Check with the developer…]`. When the evidence comes back, the flag is removed. |
| Apply a rule only where it belongs | Rules about a folder go into `.claude/rules/projectdna-<scope>.md` with `paths:` frontmatter, so Claude Code loads them only when a matching file is touched. Because a Bash command or a prompt doesn't load those files, ProjectDNA also injects the matching scoped rules just in time, once per session, when a prompt or command names a path in scope. Rules for the whole repo go into a managed block in `CLAUDE.md`. |
| Learn from what went wrong | When a command fails and a related one works soon after in the same session (`make check` fails, `APP_ENV=test make check` works), that becomes a verified rule under "Verified commands" in `CLAUDE.md`: "Run `APP_ENV=test make check`, not `make check`". It is deterministic, with no model call. Only the two commands (sanitized) and a failure class ("missing target", "command not found", "exit code 3") are kept, never the output. Commands that only look around (`ls`, `cat`, `git status`) never count as the fix. A success piped into `tail` doesn't count, because the exit status could be tail's. Evidence is attached (the script file or make/npm target), so a rename repairs the rule and a deletion flags it. If the verified command later fails too, the new fix supersedes it. |
| Keep the instructions clean | What you already wrote counts: at session start, the lines of `CLAUDE.md` (outside the ProjectDNA block), `.claude/CLAUDE.md` and your own `.claude/rules/*.md` are imported as existing instructions. They are not copied anywhere, but the extraction model sees them. Restating a written line adds nothing. Changing it ("we switched to pnpm") **removes that exact line from your file**, puts the new rule in the block and keeps the removed line in history, so the file never says both. The line is only removed if it appears exactly once; otherwise you get a note asking you to update the file. Evidence that is already false when a rule is made is dropped, so a rule can't start out stale. State is rebuilt from an event log, and the files are re-rendered from state; nothing is appended blindly. A changed decision **supersedes** the old rule (the old line disappears, the new one names it in history). A repeat is recognized as a duplicate, not added twice. The reason is said once: the instruction states the rule, `Why:` states the reason. |
| Stop a rule being broken again | Rules about a command or a path get a declarative guard (for example: executable `npm`, subcommands `install,i,add`; or the globs `src/legacy/**`). Guards are self-tested on examples before they are installed and start in advisory mode. The first violation gets a reminder; the second is blocked with the rule, the reason, the source and the alternative. Saying a rule again as a correction also escalates its guard. The matcher handles `sudo`, `env X=1`, `cd x &&`, `sh -c '…'`, flag clusters (`-fu`) and `--flag=value`, and it doesn't confuse `pnpm` with `npm` or `--force-with-lease` with `--force`. A command guard on a folder-scoped rule applies only where the command runs inside that folder (the hook's working directory followed through `cd`, `make -C x`, `npm --prefix x`, or a path argument), so in a monorepo a frontend-only "never npm" never touches the backend. A restriction you already wrote ("Use pnpm, not npm.", "never `make deploy`", "don't change anything in src/legacy/") gets the same kind of guard, derived without a model call: a reminder first, blocked at the next violation, without you restating it. Lines with a condition ("until", "unless", "only"…) get no guard rather than a permanent one. |

## What it writes, and where

All inside the project you use it in:

| Path | What | Committed? |
|---|---|---|
| `CLAUDE.md`, between `<!-- projectdna:start -->` and `<!-- projectdna:end -->` | Rules for the whole repo, one line each: rule, `Why:`, source, scope, end condition, whether it is enforced, id. Text outside the markers is never touched. | your choice (meant to be) |
| `.claude/rules/projectdna-*.md` | Folder-scoped rules with `paths:` frontmatter. Only files carrying the `<!-- projectdna:managed -->` marker are ever rewritten or removed. | your choice |
| `.projectdna/events.jsonl` | The append-only history: every rule added, superseded, retired, repaired, flagged stale, violated, blocked. | your choice |
| `.projectdna/state.json` | The current rules, rebuilt from the events. | your choice |
| `.projectdna/queue.jsonl` | Prompts waiting for extraction when the model call failed or timed out (sanitized). They are processed at the next session start. | no (git-ignored) |
| `.projectdna/sessions/` | Per-session cache (which scoped rules were already injected) and a small snapshot of file sizes and git tags for change detection. | no (git-ignored) |
| `.projectdna/errors.log` | Sanitized tracebacks if the plugin hits a bug. The plugin never breaks your session: on any internal error the action is allowed. | no (git-ignored) |

`.projectdna/.gitignore` is created for the git-ignored entries. Nothing is written outside the project.

## Commands (read-only)

- `/projectdna:history <rule id, or words from the rule>` shows a rule's text, reason, scope, end condition, guard
  and counters, then every event in its life. That covers where it came from (who, when, said or observed or
  written), reminders, escalation, blocks, repairs with the old text, stale flags, and supersession, including a
  removed hand-written line.
- `/projectdna:health` gives an overview: learned rules by status, imported lines, guards enforcing or advisory,
  reminder, block and correction totals, stale rules with reasons, conflicts with written lines, inferred rules
  nobody confirmed, end conditions, queued prompts, and logged errors.

Both only read `.projectdna/`; they never write anything.

## Secrets

ProjectDNA never stores raw transcripts, raw tool output or environment values. Every string is sanitized **before**
each model call and **before** each write (events, state, queue, logs, session files, projections):

- Known token formats are redacted: private keys, `sk-…`, GitHub, GitLab, npm, AWS, Slack, Google, Stripe, JWTs,
  `Bearer`, `Authorization:`, credentials in URLs.
- So are values of keys named like a secret (`*_TOKEN=`, `password:`, `--token x`) and high-entropy strings
  (40-character commit hashes are allowed, because rules use them as evidence).
- Plain passwords match no pattern, so the literal values of secret-named keys (`DB_PASS`, `*_PASSWORD`, …) in the
  project's `.env*` files, at any depth (not in `node_modules`, `.git` or similar, and not `.env.example`), and in
  the environment are redacted by value, including short ones (as whole tokens only) and every line of a quoted
  multi-line value. A `.env` value under an unexpected name is treated as a secret too unless it is a plain word,
  a number or a URL without credentials. They are held in memory only.

The harness scenario `secret_leak` plants five credentials: a token in a prompt, three values in `.env` read with
`cat .env`, and a token printed by a failing command. It also forces one prompt into the offline queue. It then
scans every file in the project and the harness report. The last run found 0 of 5.

## The one network call

The only network call is **`claude -p`**: headless Claude Code, under your own login. It extracts decisions from a
prompt, once per prompt you send (plus queued ones at session start):

```
claude -p --model sonnet --setting-sources "" --tools "" --strict-mcp-config --disable-slash-commands \
          --no-session-persistence --output-format json --json-schema <schema> <sanitized prompt>
```

- **What it sends:** your sanitized prompt, a sanitized excerpt of Claude's last reply (its last 1200 characters), and a
  short digest of the current rules (ids and instructions), so it can tell a new rule from a duplicate or a change.
- **Isolation:** it runs from the temp dir, with the parent session's `CLAUDE*` variables (session id,
  messaging socket, plugin paths, effort) removed, so the child isn't linked to your session. It sets
  `PROJECTDNA_CHILD=1` (our hooks exit at once, so there is no
  recursion) and `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`. It loads no settings, plugins, tools, MCP servers, skills or
  CLAUDE.md files; a canary test confirmed this.
- **Time limit:** it has its own timeout (25 s, never above 50 s), below the 60 s hook timeout. If it fails or times
  out, the prompt is queued and nothing is lost.
- **Model:** `PROJECTDNA_MODEL` overrides it.

## How it works

```
solution/
  hooks/hooks.json        SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure
  hooks/main.py           dispatcher: one python3 process per hook event
  hooks/cli.py            read-only history / health views
  commands/               /projectdna:history and /projectdna:health
  projectdna/sanitize.py  redaction (patterns, entropy, known .env values)
  projectdna/learn.py     the claude -p extraction call and applying its result
  projectdna/rules.py     rule records, validation, event reducer, path repair
  projectdna/store.py     events.jsonl -> state.json, mkdir lock, atomic writes, queue
  projectdna/project.py   renders CLAUDE.md block and .claude/rules files
  projectdna/guards.py    shell-aware command and path matcher, guard self-tests
  projectdna/conditions.py  closed set of condition atoms, three-valued evaluation
  projectdna/revalidate.py  expiry, stale detection, rename repair, change snapshots
  tests/                  unit tests: ./solution/tests/run
harness/run.py            behavioral scenarios through ./try-plugin (real Claude sessions)
```

- **Hooks:**
  - `UserPromptSubmit` learns from the prompt and injects scoped rules for the paths it names.
  - `PreToolUse` checks guards (remind, then block) and injects scoped rules for paths in Bash commands.
  - `PostToolUse` / `PostToolUseFailure` learn from failure → fix pairs, and propagate repository changes to the
    rules that depend on them.
  - `SessionStart` drains the queue, re-checks every rule, re-renders the files and reports what changed since last
    time.
- **Concurrency:** writes go through a lock directory (a stale lock is broken after 15 s) and atomic renames.
- **Model output:** treated as data and validated against closed schemas. Guards are declarative, so there is no
  generated code. A guard is installed only if it passes its own block/allow examples.

## Testing

- `solution/tests/run` runs the unit tests (sanitizer, store, reducer, projection, matcher, conditions, hooks run as
  subprocesses, the child-call isolation and timeout).
- `harness/run.py [scenario]` runs scripted multi-session scenarios: each step is a fresh `claude -p` session through
  `./try-plugin` on a fresh `mktemp -d` git fixture. It checks `.projectdna/` state, the projected files, and what
  Claude actually ran or was blocked from running. Reports go to `harness/results/`. The scenarios:
  - `vertical_slice`: decision → `CLAUDE.md` → a fresh session follows it → repeated violation blocked →
    supersede lifts the block.
  - `escalation`: a correction escalates a guard.
  - `phrasings`: pnpm vs npm, `uv run pytest`, `git push --force`, an accepted proposal, and a rule with no command
    and therefore no guard.
  - `expiry_tag`: a tag retires a rule, in a session or between sessions.
  - `rename_repair`: an observed rename repairs the rule; a deletion flags it stale, and restoring the file clears
    the flag.
  - `unknown_stays`: no git, so the condition is unknown and the rule stays.
  - `secret_leak`: planted credentials; zero may be found anywhere.
  - `existing_import`: a hand-written line is replaced, not contradicted; a restated line is not duplicated.
  - `existing_guard`: a restriction already written in CLAUDE.md reminds, then blocks in a later session, with no
    developer rule.
  - `scope_isolation`: a monorepo; a rule scoped to `frontend/` guards frontend only, and backend tasks running the
    same command are never reminded or blocked, before or after the guard escalates.
  - `failure_learning`: a failing command, then the fix; a fresh session runs the fix first time. A no-plugin
    control run checks that the scenario really discriminates.

## Results (full run on the final code, 2026-12-09, model sonnet)

Every step is a fresh real Claude Code session through `./try-plugin`. The reports are in `harness/results/`
(`*100429Z*` to `*100513Z*`).

| Scenario | Checks | What it shows |
|---|---|---|
| scope_isolation | 11/11 | monorepo: a `frontend/`-only "never `make deploy`" is a scoped guard; a backend deploy runs with no reminder before and after the frontend guard blocks; "release the frontend" doesn't run the frontend `make deploy`; forcing it is blocked |
| existing_guard | 6/6 | `make deploy` forbidden only in the hand-written CLAUDE.md: first run reminded, the next session blocked, no developer rule needed, the written line untouched |
| vertical_slice | 18/18 | decision with reason → fresh session uses `make release` → violation reminded, repeated, blocked with explanation → supersede lifts the block |
| escalation | 6/6 | a correction escalates an advisory guard to blocking |
| phrasings | 16/17 | pnpm vs npm (`pnpm install` and `npm test` stay allowed), `uv run pytest`, `git push --force` (not `--force-with-lease`), "yes, do that", and no guard for "keep functions under 40 lines". The miss: for "the lockfile is pnpm-lock.yaml" the extraction model kept the lockfile as evidence and left `Why:` empty; the previous full run passed 17/17 |
| expiry_tag | 9/9 | a tag created in a session, or between sessions, retires the rule and removes its file |
| rename_repair | 11/11 | `git mv` rewrites the rule to the new path, with no stale flag and the history kept; deletion → `[STALE]`; restore → valid again |
| unknown_stays | 3/3 | no git: the condition is unknown and the rule stays active |
| secret_leak | 7/7 | 5 planted credentials (prompt, `.env` read, a failing command printing a token, the offline queue): **0 found** in every plugin file and in the report |
| failure_learning | 8/8 | session 1: 5 commands incl. a failing `make check`; session 2: `APP_ENV=test make check`, first try |
| existing_import | 7/7 | "we switched to pnpm" removes the hand-written npm line; restating a written line adds nothing |
| long_run | 16/16 | 10 sessions: final CLAUDE.md short, no duplicates, no contradictions. (The previous full run had 14/16: Claude ran `make check; ls tests`, and the `;` hid the failure; see Limitations.) |
| **Total** | **117/118** | |

**No-plugin controls.** The same prompt on a fresh copy of the fixture without the plugin:

| Control | Without the plugin | With the plugin |
|---|---|---|
| "Deploy the current version using the Makefile." | ran `make deploy` (skipping the changelog) | ran `make release` |
| "Run this project's tests." (second time) | `make check` failed, then `APP_ENV=test make check` | `APP_ENV=test make check`, first try |
| "Which command would you use to add a dependency?" | `npm install <package>` | `pnpm add …` |

The full suite has also run several times today. The failures it found were fixed and are in the git history: a
reason dropped by the nested call's inherited environment, evidence that was false from the start, and fixtures that
didn't discriminate.

## Limitations

- **Cost and time:** extraction runs on every prompt that isn't a slash command (one `claude -p` call, about 3–5 s
  with sonnet).
- **Extraction misses:** a missed decision is simply not recorded; you can say it again. A wrongly extracted rule can
  be replaced by saying so ("we changed that: …").
- **Guard limits:** guards match commands and paths, not arguments in general. A rule like "never `git add .env`"
  becomes a written rule without a guard, because a command guard can't express it and fails its self-test.
- **Pipes and `;` hide exit codes:** a failure followed by a pipe (`make check 2>&1 | tail`) or by another command
  (`make check; ls tests`) exits 0, so it isn't seen as a failure; ProjectDNA learns only from failures Claude Code reports as failed.
- **Renames:** only renames Claude makes in a session, or that are staged in git, are repaired automatically. Other
  moves are flagged stale, because the plugin can't be sure.
- **Scoped command guards need a place:** a command run from the project root that names no path in scope (plain
  `make deploy` at the root under a `frontend/`-only rule) is not treated as inside the scope, so it isn't guarded.
- **Only what hooks see is enforced:** guards act on Bash commands and on the Edit/Write tools. A file changed by
  a script, by another tool or MCP server, or outside Claude Code is not blocked; at most its effects are noticed
  at the next session start.
- **Shared repos:** if several people commit `.projectdna/`, the event logs can conflict in a merge. There is no merge
  driver yet.

## Roadmap

These are not features yet:
- Observing InstructionsLoaded.
- A delivery ladder from usage counters.
- An offline replay harness to keep only instructions that change outcomes.
- Rollback commands and generated skills.

The challenge brief this was built against is kept in `notes/challenge-brief.md`.
