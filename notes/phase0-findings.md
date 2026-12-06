# Phase 0 findings (2026-12-09, Claude Code 2.1.337, macOS)

Probe: `dev/probe.py` + `dev/probe-hooks.json` (logs field names, types, lengths only). Copy the hooks file to
`solution/hooks/hooks.json` and point it at the probe to rerun.

| Question | Result |
|---|---|
| Runtime | `python3` 3.9.6 (system), `node` 26. Use Python stdlib, 3.8-compatible syntax. |
| Common hook fields | `session_id, transcript_path, cwd, hook_event_name`; tool events add `prompt_id, permission_mode, effort{level}, tool_name, tool_input, tool_use_id`. |
| PreToolUse Bash | `tool_input{command, description}` |
| PostToolUse Bash (exit 0) | `tool_response{stdout, stderr, interrupted, isImage, noOutputExpected}`, `duration_ms` |
| Failing Bash (non-zero exit) | Fires **PostToolUseFailure**, not PostToolUse. Fields: `error` (str, starts `Exit code N`), `is_interrupt` (bool). No stdout/stderr/exit-code fields. |
| PostToolUse Read | `tool_response{type, file{filePath, content, numLines, startLine, totalLines}}` |
| UserPromptSubmit | `prompt, prompt_id, permission_mode` + common |
| SessionStart | `source` + common |
| `claude -p` from a hook | Works: `claude -p --model haiku` with `PROJECTDNA_CHILD=1`, stdin=/dev/null → rc 0, 3.6 s. Child hooks exit at once on the guard. |
| `.claude/rules/*.md` with `paths:` | Supported. Rule loaded only after a matching file was read (behavioral marker appeared for `src/a.js`, not for `docs/x.md`). `InstructionsLoaded` fires with `load_reason: path_glob_match`, `globs`, `trigger_file_path`. |
| Gotcha | Claude Code will **not** load CLAUDE.md or `.claude/rules` from a folder laid out like a session scratchpad (`claude/s/<digits>/scratchpad`). Fixture repos must be made with `mktemp -d` elsewhere. |
| Gotcha | A model asked to run `false` may wrap it (`false; echo $?`) so it succeeds. Harness prompts must pin the exact command. |

## Plan changes implied

1. Failure learning listens on **PostToolUseFailure** (parse `Exit code N` from `error`) and on **PostToolUse** for the later success.
2. Scoped rules: project to `.claude/rules/projectdna-<slug>.md` with `paths:` (native, verified). PreToolUse injection stays for Bash commands and as a fallback, but is secondary.
3. Harness fixtures: `mktemp -d` outside any scratchpad, run via `./try-plugin <dir> -p ... </dev/null`.
4. Optional later: `InstructionsLoaded` (path_glob_match) can count `delivered` for scoped rules.
