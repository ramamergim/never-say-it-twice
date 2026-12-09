"""Learning from what the developer says: one `claude -p` call per prompt, strict JSON out, strict validation in.

The model only proposes. Every candidate is validated here and turned into events; anything invalid is dropped.
The only network call this plugin makes is this `claude -p` (headless Claude Code with the user's own login).
"""
import hashlib
import json
import os
import subprocess

from . import conditions, existing, guards, rules
from .sanitize import redact

MODEL = os.environ.get("PROJECTDNA_MODEL", "sonnet")
# Below the UserPromptSubmit hook timeout (60 s in hooks/hooks.json), never above 50 s.
TIMEOUT = min(int(os.environ.get("PROJECTDNA_TIMEOUT", "25")), 50)

_ATOM = {
    "type": "object",
    "properties": {
        "type": {"enum": ["git_tag_exists", "file_exists", "file_missing", "json_field_matches",
                          "package_script_exists", "date_after"]},
        "path": {"type": "string"}, "pattern": {"type": "string"}, "file": {"type": "string"},
        "field": {"type": "string"}, "name": {"type": "string"}, "date": {"type": "string"},
    },
    "required": ["type"],
}

SCHEMA = {
    "type": "object",
    "required": ["candidates"],
    "properties": {"candidates": {"type": "array", "items": {
        "type": "object",
        "required": ["op", "instruction", "is_correction", "author_kind"],
        "properties": {
            "op": {"enum": ["add", "supersede", "duplicate", "retire", "none"]},
            "target_id": {"type": "string"},
            "is_correction": {"type": "boolean"},
            "instruction": {"type": "string"},
            "rationale": {"type": "string"},
            "reason_quote": {"type": "string"},
            "author_kind": {"enum": ["explicit_user", "accepted_proposal", "inferred"]},
            "scope_paths": {"type": "array", "items": {"type": "string"}},
            "expires_when": _ATOM,
            "evidence": {"type": "array", "items": _ATOM},
            "guard": {
                "type": "object",
                "properties": {
                    "type": {"enum": ["command", "path_protect"]},
                    "executable": {"type": "string"},
                    "subcommands": {"type": "array", "items": {"type": "string"}},
                    "flags": {"type": "array", "items": {"type": "string"}},
                    "globs": {"type": "array", "items": {"type": "string"}},
                    "alternative": {"type": "string"},
                    "should_block": {"type": "array", "items": {"type": "string"}},
                    "should_allow": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["type"],
            },
            "enforce_immediately": {"type": "boolean"},
        },
    }}},
}

SYSTEM = """You maintain a coding project's memory of durable decisions. You read one developer message (and the
assistant message just before it) and return JSON candidates. Most messages contain NO durable decision: then
return {"candidates": []}.

A durable decision is a convention, constraint, preference or project fact meant to hold beyond the current task:
"use pnpm, not npm", "don't touch src/legacy until v2.4 is tagged", "tests run with make test". NOT durable: a
one-off task ("fix this bug", "run make deploy now"), a question, small talk, an instruction for this reply only.
A one-off action on files ("rename scripts/test.sh to scripts/run.sh", "move X to Y", "delete Z") is a task, not a
decision: return no candidate for it, and never supersede or retire a rule because a task touches a file the rule
mentions (rule paths are updated automatically when files move).

Ops:
- add: a new decision. instruction = one short imperative sentence a future assistant can follow. It states the
  rule only; the reason goes in rationale, never in the instruction too.
- supersede: the message changes or reverses an EXISTING rule (give its id as target_id). instruction = the new
  rule. If the new state needs no rule at all, use retire instead.
- retire: the message ends an existing rule without a replacement ("that rule no longer applies", "X is fine now").
- duplicate: the message restates an existing rule with the same meaning (target_id). is_correction = true when the
  developer is repeating it because the assistant broke it or is about to.
- none: nothing to record.
Existing rules marked "existing project file" are lines the developer already wrote in CLAUDE.md or .claude/rules.
Treat them like any other rule: a restatement is a duplicate of it, a change is a supersede of it (target_id = its
id), an end is a retire of it. Never add a rule that contradicts one of them: supersede it.

Fields:
- author_kind: explicit_user if the developer stated it; accepted_proposal if they accepted something the
  assistant proposed ("yes, do that from now on") - then write the instruction from the proposal; inferred otherwise.
- rationale: the reason ONLY if the developer (or the accepted proposal) gave one. Never invent one. "" if none.
  Any explanation or supporting fact the developer gives for the decision is the reason, with or without
  "because" (e.g. a clause after a comma or semicolon that says why): put it here and leave it out of instruction.
  Example: "deploy only from main, staging breaks otherwise" -> instruction "Deploy only from main.",
  rationale "Staging breaks otherwise.", reason_quote "staging breaks otherwise".
- reason_quote: the developer's own words that give the reason, copied exactly from the message; "" if none.
- scope_paths: project-relative folders/files/globs the rule is limited to (e.g. "src/legacy/**"); [] if repo-wide.
- expires_when: only if an end condition is stated and expressible: git_tag_exists{pattern}, file_exists{path},
  file_missing{path}, json_field_matches{file,field,pattern}, package_script_exists{name}, date_after{date YYYY-MM-DD}.
- evidence: facts the rule relies on that can be checked (e.g. file_exists scripts/test.sh, package_script_exists test).
- guard: include one whenever the rule steers away from a specific shell command, including soft wording
  ("don't run X", "never X", "prefer Y over X", "use Y instead of X", "use pnpm, not npm"): type command,
  executable = the program to avoid ("npm", "make"), subcommands = the avoided subcommands incl. aliases
  (["install","i","add"]; [] = any use of the program), flags = only when the rule is about a flag, with its
  short form (git push --force: subcommands ["push"], flags ["--force","-f"]; else []). For rules against editing specific files: type
  path_protect with globs. alternative = what to do instead. should_block/should_allow = 2 example commands (or
  paths) each. A guard only reminds at first; the plugin blocks only after the rule is broken again, so include it
  even for preferences. No guard for rules that name no command or file.
- enforce_immediately: true only if the developer says the action must never happen, must be blocked, or is
  dangerous. Otherwise false (the plugin reminds first and blocks on repeat).
Never put secret values (keys, tokens, passwords) in any field."""


def last_assistant_text(transcript_path, limit=1200):
    """Short, sanitized excerpt of the last assistant message (so "yes, do that" can accept a proposal)."""
    if not transcript_path or not os.path.exists(transcript_path):
        return ""
    try:
        with open(transcript_path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 400000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") != "assistant":
            continue
        content = (ev.get("message") or {}).get("content")
        texts = [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
        text = " ".join(" ".join(texts).split())
        if text:
            return redact(text[-limit:])
    return ""


def rules_digest(state):
    out = []
    for r in state.get("rules", {}).values():
        if r.get("status") in rules.LIVE:
            out.append({"id": r["id"], "instruction": r["instruction"],
                        "scope": r.get("scope", {}).get("paths") or "repo-wide",
                        "from": "existing project file" if r["source"]["kind"] == "existing_instruction" else "learned"})
    return out


def build_prompt(prompt, excerpt, state):
    return "%s\n\nExisting rules (JSON):\n%s\n\nAssistant's previous message (may be empty):\n<<<\n%s\n>>>\n\n" \
           "Developer's message:\n<<<\n%s\n>>>\n\nReturn the JSON." % (
               SYSTEM, json.dumps(rules_digest(state)), excerpt, redact(prompt[:4000]))


# Kept for the child: how to reach the model (auth, provider, config dir). Every other CLAUDE* variable belongs to
# the parent session (its id, messaging socket, bridge, plugin paths, effort) and is dropped, so the child is a
# fresh, unlinked process that behaves the same inside a session as outside one.
_KEEP_ENV = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
             "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_SKIP_VERTEX_AUTH",
             "CLAUDE_CODE_API_KEY_HELPER_TTL_MS", "CLAUDE_CODE_MAX_OUTPUT_TOKENS")


def child_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE") or k in _KEEP_ENV}
    env.pop("ENABLE_IDE_INTEGRATION", None)
    env.update(PROJECTDNA_CHILD="1", CLAUDE_CODE_DISABLE_CLAUDE_MDS="1")
    return env


def call_model(text, timeout=None):
    """Run `claude -p` once. Returns the parsed object, or None on any failure (the caller then queues).

    The child is isolated: PROJECTDNA_CHILD=1 makes our own hooks exit at once; --setting-sources ""
    loads no user/project settings (so no plugins, hooks or permissions from them); CLAUDE_CODE_DISABLE_CLAUDE_MDS
    stops CLAUDE.md discovery; no tools, no MCP, no skills; it runs from the temp dir, not the project.
    Its timeout stays below the hook timeout so a slow model never kills the hook.
    """
    env = child_env()
    cmd = ["claude", "-p", "--model", MODEL, "--setting-sources", "", "--tools", "", "--strict-mcp-config",
           "--disable-slash-commands", "--no-session-persistence", "--output-format", "json",
           "--json-schema", json.dumps(SCHEMA), text]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout or TIMEOUT, env=env,
                           stdin=subprocess.DEVNULL, cwd=os.environ.get("TMPDIR", "/tmp"))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    try:
        out = json.loads(p.stdout)
    except ValueError:
        return None
    so = out.get("structured_output")
    if isinstance(so, dict):
        return so
    try:
        return json.loads(out.get("result") or "")
    except ValueError:
        return None


def candidate_id(session, prompt):
    return "c-" + hashlib.sha1(("%s\n%s" % (session, prompt)).encode("utf-8", "replace")).hexdigest()[:16]


def _guard_from(cand):
    g = cand.get("guard")
    if not isinstance(g, dict):
        return None
    return rules.validate_guard({
        "type": g.get("type"),
        "config": {"executable": g.get("executable"), "subcommands": g.get("subcommands") or [],
                   "flags": g.get("flags") or [],
                   "globs": g.get("globs") or []},
        "alternative": g.get("alternative"),
        "tests": {"block": g.get("should_block") or [], "allow": g.get("should_allow") or []},
    })


def grounded_reason(cand, said):
    """The model's rationale; if empty, the developer's exact words, but only if they really said them."""
    rat = cand.get("rationale") if isinstance(cand.get("rationale"), str) else ""
    if rat.strip():
        return rat
    q = cand.get("reason_quote") if isinstance(cand.get("reason_quote"), str) else ""
    q = q.strip().strip("\"'")
    norm = lambda x: " ".join(x.lower().split())
    if len(q) >= 6 and said and norm(q) in norm(said):
        return q[0].upper() + q[1:]
    return ""


def apply(store, state, result, session="", author="", at=None, said=""):
    """Turn validated candidates into events. Returns human-readable notes for the session context."""
    notes, evs = [], []
    live = {rid: r for rid, r in state.get("rules", {}).items() if r.get("status") in rules.LIVE}
    cands = (result or {}).get("candidates") if isinstance(result, dict) else None
    for cand in (cands or [])[:5]:
        if not isinstance(cand, dict):
            continue
        op = cand.get("op")
        target = live.get(cand.get("target_id") or "")
        if op == "duplicate" and target:
            if cand.get("is_correction"):
                evs.append({"type": "rule_repeated", "rule_id": target["id"], "session": session,
                            "data": {"is_correction": True}})
                g = target.get("guard")
                if g and g.get("mode") == "advisory":
                    evs.append({"type": "guard_escalated", "rule_id": target["id"], "session": session,
                                "data": {"reason": "developer had to repeat the rule"}})
                    notes.append("Rule repeated by the developer; its guard now blocks: %s" % target["instruction"])
                else:
                    notes.append("Rule repeated by the developer (correction recorded): %s" % target["instruction"])
            continue
        if op == "retire" and target and cand.get("author_kind") not in ("explicit_user", "accepted_proposal") \
                and target["source"]["kind"] in ("explicit_user", "accepted_proposal", "existing_instruction"):
            continue  # only the developer ends what the developer said or wrote
        if op == "retire" and target:
            if target["source"]["kind"] == "existing_instruction":
                removed = existing.remove_line(store.root, target)
                if removed:
                    evs.append({"type": "rule_retired", "rule_id": target["id"], "session": session,
                                "data": {"reason": redact((cand.get("rationale") or "the developer ended it")[:200]),
                                         "removed_line": redact(removed), "file": target["written"]["file"]}})
                    notes.append("Removed from %s (the developer ended it): %s"
                                 % (target["written"]["file"], target["instruction"]))
                    continue
                notes.append("The developer ended a rule written in %s; that file is theirs, so update it there: %s"
                             % (target["source"].get("origin") or "a project file", target["instruction"]))
                continue
            evs.append({"type": "rule_retired", "rule_id": target["id"], "session": session,
                        "data": {"reason": redact((cand.get("rationale") or "the developer ended it")[:200])}})
            notes.append("Retired: %s" % target["instruction"])
            continue
        if op not in ("add", "supersede"):
            continue
        kind = cand.get("author_kind") if cand.get("author_kind") in ("explicit_user", "accepted_proposal") else "inferred"
        if kind == "inferred" and op == "supersede" and target and \
                target["source"]["kind"] in ("explicit_user", "accepted_proposal", "existing_instruction"):
            continue  # a guess never replaces what the developer said or wrote
        d = {"instruction": cand.get("instruction"), "rationale": grounded_reason(cand, said),
             "scope_paths": cand.get("scope_paths") or [], "expires_when": cand.get("expires_when"),
             "evidence": cand.get("evidence") or [],
             "source": {"kind": kind, "author": author, "session": session, "at": at or rules.today()}}
        if op == "supersede" and target:
            d["supersedes"] = [target["id"]]
        rule = rules.make_rule(d)
        if not rule:
            continue
        # Evidence must hold when the rule is made: a fact that is already false (a lockfile not yet generated)
        # was never true, so it can't later "go stale". Unknown is kept.
        rule["evidence"] = [a for a in rule["evidence"] if conditions.evaluate(a, store.root) is not False]
        g = _guard_from(cand)
        if g:
            exe = (g.get("config") or {}).get("executable")
            in_scope = (lambda ex, r=rule, e=exe: any(rules.scope_matches(r, p) for p in
                        guards.command_places(ex, "", store.root, e) if p)) if rule["scope"]["paths"] else None
            fails = guards.self_test(g, in_scope)
            if fails:
                notes.append("Guard not installed (failed its own tests: %s)" % "; ".join(fails[:2]))
                g = None
            elif cand.get("enforce_immediately") and kind == "explicit_user":
                g["mode"] = "enforce"
        rule["guard"] = g
        removed = None
        if op == "supersede" and target and target["source"]["kind"] == "existing_instruction":
            removed = existing.remove_line(store.root, target)
        if op == "supersede" and target and removed:
            evs.append({"type": "rule_added", "rule_id": rule["id"], "session": session, "data": {"rule": rule}})
            evs.append({"type": "rule_superseded", "rule_id": target["id"], "session": session,
                        "data": {"new_id": rule["id"], "removed_line": redact(removed),
                                 "file": target["written"]["file"]}})
            notes.append("Replaced the line in %s: \"%s\" -> \"%s\" (now kept in the ProjectDNA block)"
                         % (target["written"]["file"], target["instruction"], rule["instruction"]))
        elif op == "supersede" and target and target["source"]["kind"] != "existing_instruction":
            evs.append({"type": "rule_added", "rule_id": rule["id"], "session": session, "data": {"rule": rule}})
            evs.append({"type": "rule_superseded", "rule_id": target["id"], "session": session,
                        "data": {"new_id": rule["id"]}})
            notes.append("Replaced: \"%s\" -> \"%s\"" % (target["instruction"], rule["instruction"]))
        else:
            if op == "supersede" and target:  # conflicts with a hand-written rule: never edit their file
                rule["conflicts_with"] = [target["id"]]
                notes.append("Conflicts with a rule in %s (\"%s\"); the developer should update that file."
                             % (target["source"].get("origin") or "a project file", target["instruction"]))
            evs.append({"type": "rule_added", "rule_id": rule["id"], "session": session, "data": {"rule": rule}})
            notes.append("Recorded: %s%s" % (rule["instruction"],
                                              " (blocked from now on)" if g and g["mode"] == "enforce" else ""))
        live[rule["id"]] = rule
    if evs:
        store.commit(evs)
    return notes
