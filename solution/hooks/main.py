#!/usr/bin/env python3
"""ProjectDNA hook entry point: `main.py <Event>` with the hook input on stdin.

Never breaks Claude Code: any internal error allows the action and is logged (sanitized) to
.projectdna/errors.log. Exits at once inside the nested `claude -p` (PROJECTDNA_CHILD=1).
"""
import json
import os
import posixpath
import re
import subprocess
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from projectdna import conditions, existing, failures, guards, learn, project, revalidate, rules  # noqa: E402
from projectdna.sanitize import load_known, redact  # noqa: E402
from projectdna.store import Store  # noqa: E402

DRAIN_BUDGET = 90  # seconds of the 120 s SessionStart hook timeout spent draining the queue
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
_PATHISH = re.compile(r"[\w.@~-]*/[\w./@-]*|[\w-]+\.[A-Za-z0-9]{1,6}\b")


# ---------------------------------------------------------------- helpers
def emit(event, context=None, deny=None):
    out = {"hookSpecificOutput": {"hookEventName": event}}
    if deny:
        out["hookSpecificOutput"]["permissionDecision"] = "deny"
        out["hookSpecificOutput"]["permissionDecisionReason"] = deny
    if context:
        out["hookSpecificOutput"]["additionalContext"] = context
    if deny or context:
        sys.stdout.write(json.dumps(out))


def project_root(data):
    return os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()


def git_author(root):
    try:
        p = subprocess.run(["git", "-C", root, "config", "user.name"], capture_output=True, text=True, timeout=3)
        return p.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def session_cache(store, sid):
    safe = re.sub(r"[^A-Za-z0-9_-]", "", sid or "none")[:64] or "none"
    path = os.path.join(store.dir, "sessions", safe + ".json")
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {"injected": []}
    return path, data


def save_cache(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def scoped_for_paths(store, state, sid, paths):
    """Live scoped rules matching any of the paths, each delivered at most once per session."""
    if not paths:
        return []
    path, cache = session_cache(store, sid)
    out = []
    for r in state.get("rules", {}).values():
        if r.get("status") not in rules.LIVE or not r.get("scope", {}).get("paths"):
            continue
        if r["id"] in cache["injected"] or r["source"]["kind"] == "existing_instruction":
            continue
        if any(rules.scope_matches(r, p) for p in paths):
            out.append(r)
            cache["injected"].append(r["id"])
    if out:
        save_cache(path, cache)
    return out


def paths_in(text, root):
    out = []
    for m in _PATHISH.findall(text or ""):
        rel = guards.rel_path(root, m.strip("'\"`.,;:()"))
        if rel and rel not in out:
            out.append(rel)
    # a bare top-level folder name ("release the frontend") also names a place
    for w in re.findall(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", text or ""):
        w = w.rstrip(".-")
        if w and w not in out and not w.startswith(".") and os.path.isdir(os.path.join(root, w)):
            out.append(w)
    return out[:30]


def block_reason(rule, action):
    src = rule.get("source", {})
    who = project._KIND_LABEL.get(src.get("kind"), "developer")
    if src.get("author"):
        who = "%s (%s)" % (src["author"], who)
    alt = (rule.get("guard") or {}).get("alternative")
    parts = ["ProjectDNA blocked %s." % action,
             "Rule: %s" % project._sentence(rule["instruction"]),
             "Why: %s" % (project._sentence(rule.get("rationale")) or "not stated."),
             "Source: %s, %s." % (who, (src.get("at") or "")[:10])]
    if alt:
        parts.append("Instead: %s" % project._sentence(alt))
    parts.append("If the developer has changed this decision, ask them to say so; the rule will then be replaced.")
    return redact(" ".join(parts))


# ---------------------------------------------------------------- events
def on_user_prompt(data, store):
    prompt = data.get("prompt") or ""
    sid = data.get("session_id") or ""
    root = store.root
    notes = []
    if prompt.strip() and not prompt.lstrip().startswith("/"):
        cpath, cache = session_cache(store, sid)
        cache["purpose"] = failures.prompt_purpose(prompt)  # task words only, from a fixed vocabulary
        save_cache(cpath, cache)
        state = store.load_state()
        excerpt = learn.last_assistant_text(data.get("transcript_path"))
        result = learn.call_model(learn.build_prompt(prompt, excerpt, state))
        if result is None:
            store.queue_add({"id": learn.candidate_id(sid, prompt), "session": sid, "prompt": redact(prompt[:4000]),
                             "excerpt": excerpt, "at": rules.today()})
        else:
            notes = learn.apply(store, state, result, session=sid, author=git_author(root),
                                said=prompt + "\n" + excerpt)
    state = store.load_state()
    scoped = scoped_for_paths(store, state, sid, paths_in(prompt, root))
    lines = []
    if notes:
        lines.append("ProjectDNA updated the project memory:")
        lines += ["- " + n for n in notes]
    if scoped:
        lines.append("ProjectDNA rules for the paths in this task:")
        lines += [project.render_rule(r) for r in scoped]
    emit("UserPromptSubmit", "\n".join(lines) if lines else None)


def _expired(store, rule, sid):
    """Re-check the rule's end condition now (no per-session cache: a tag can appear mid-session).

    True only if the rule really was retired by that check; a stale mark or a repair is not an expiry."""
    if not (rule.get("expires_when") or {}).get("condition"):
        return False
    revalidate.check(store, store.load_state(), rule_ids=[rule["id"]], session=sid)
    now = store.load_state().get("rules", {}).get(rule["id"]) or {}
    return now.get("status") == "retired"


def command_in_scope(rule, cmd, cwd_rel, root):
    """A command guard of a scoped rule applies only when the guarded command runs inside that scope."""
    if not (rule.get("scope") or {}).get("paths"):
        return True
    exe = ((rule.get("guard") or {}).get("config") or {}).get("executable")
    return any(rules.scope_matches(rule, p) for p in guards.command_places(cmd, cwd_rel, root, exe) if p)


def _violation(store, rule, sid, action, event):
    """Apply advisory/enforce policy. Returns (deny_reason, context)."""
    if _expired(store, rule, sid):
        return None, "ProjectDNA: the rule \"%s\" just ended (its end condition is met), so this is allowed." \
            % rule["instruction"]
    g = rule["guard"]
    if g["mode"] == "enforce":
        store.commit([{"type": "violation_blocked", "rule_id": rule["id"], "session": sid,
                       "data": {"action": redact(action[:200])}}])
        return block_reason(rule, action), None
    if rule["stats"]["attempts"] >= 1:  # second attempt: escalate and block
        store.commit([{"type": "guard_escalated", "rule_id": rule["id"], "session": sid,
                       "data": {"reason": "broken again after a reminder"}},
                      {"type": "violation_blocked", "rule_id": rule["id"], "session": sid,
                       "data": {"action": redact(action[:200])}}])
        rule = store.load_state()["rules"][rule["id"]]
        return block_reason(rule, action), None
    store.commit([{"type": "violation_attempted", "rule_id": rule["id"], "session": sid,
                   "data": {"action": redact(action[:200])}}])
    return None, ("ProjectDNA reminder: this goes against a project rule. %s Next time it will be blocked."
                  % project.render_rule(rule)[2:])


def on_pre_tool(data, store):
    if not os.path.exists(store.state_path):
        return
    tool = data.get("tool_name") or ""
    ti = data.get("tool_input") or {}
    sid = data.get("session_id") or ""
    state = store.load_state()
    active = [r for r in state.get("rules", {}).values() if r.get("status") == "active" and r.get("guard")]
    context = []
    if tool == "Bash":
        cmd = ti.get("command") or ""
        cwd_rel = guards.rel_path(store.root, data.get("cwd") or store.root)
        cwd_rel = "" if not cwd_rel or cwd_rel == "." or cwd_rel.startswith("..") else cwd_rel
        for r in active:
            if r["guard"]["type"] == "command" and guards.matches(r["guard"], cmd=cmd) \
                    and command_in_scope(r, cmd, cwd_rel, store.root):
                deny, ctx = _violation(store, r, sid, "`%s`" % cmd.strip()[:200], "Bash")
                if deny:
                    return emit("PreToolUse", deny=deny)
                context.append(ctx)
        scoped = scoped_for_paths(store, state, sid, paths_in(cmd, store.root)
                                  + [p for p in guards.command_places(cmd, cwd_rel, store.root) if p])
        context += [project.render_rule(r) for r in scoped]
    elif tool in EDIT_TOOLS:
        rel = guards.rel_path(store.root, ti.get("file_path") or ti.get("notebook_path") or "")
        for r in active:
            if r["guard"]["type"] == "path_protect" and guards.matches(r["guard"], rel=rel):
                deny, ctx = _violation(store, r, sid, "editing %s" % rel, tool)
                if deny:
                    return emit("PreToolUse", deny=deny)
                context.append(ctx)
    emit("PreToolUse", "\n".join(context) if context else None)


def on_session_start(data, store):
    notes = []
    existing.sync(store, store.load_state(), session=data.get("session_id") or "")
    items = store.queue_take() if os.path.exists(store.queue_path) else []
    t0 = time.time()
    for it in items:
        left = DRAIN_BUDGET - (time.time() - t0)
        if left < 5:  # out of time: keep the rest queued for the next session start
            store.queue_add(it)
            continue
        state = store.load_state()
        result = learn.call_model(learn.build_prompt(it.get("prompt", ""), it.get("excerpt", ""), state),
                                  timeout=min(learn.TIMEOUT, left))
        if result is None:
            store.queue_add(it)
            continue
        notes += learn.apply(store, state, result, session=it.get("session", ""), author=git_author(store.root),
                             at=it.get("at"), said=it.get("prompt", "") + "\n" + it.get("excerpt", ""))
    if os.path.exists(store.state_path):
        notes += revalidate.check(store, store.load_state(), renames=revalidate.git_renames(store.root),
                                  session=data.get("session_id") or "")
        store.commit([])  # re-project and heal
        write_snapshot(store, store.load_state())
    if notes:
        emit("SessionStart", "ProjectDNA changes since last time:\n" + "\n".join("- " + n for n in notes))


def snapshot_path(store):
    return os.path.join(store.dir, "sessions", "snapshot.json")


def write_snapshot(store, state, snap=None):
    snap = snap if snap is not None else revalidate.snapshot(store.root, state.get("deps", {}))
    save_cache(snapshot_path(store), snap)


def learn_outcome(data, store):
    """Failure -> resolution: remember a failed command; when a related one works, keep that as a rule."""
    cmd = (data.get("tool_input") or {}).get("command") or ""
    sid = data.get("session_id") or ""
    path, cache = session_cache(store, sid)
    notes = []
    if data.get("hook_event_name") == "PostToolUseFailure":
        err = data.get("error") or ""
        if data.get("is_interrupt") or "ProjectDNA blocked" in err:
            return notes
        rec = failures.on_failure(cache, cmd, err, failures.purpose_of(store.load_state(), cmd))
        save_cache(path, cache)
        if rec:
            store.commit([{"type": "failure_observed", "session": sid,
                           "data": {"signature": rec["command"], "kind": rec["kind"]}}])
        return notes
    if not cache.get("failures"):
        return notes
    m = failures.on_success(cache, cmd)
    save_cache(path, cache)
    if not m:
        return notes
    rec, _shared = m
    state = store.load_state()
    dup, sup = failures.existing(state, cmd, rec["command"])
    if dup:
        store.commit([{"type": "rule_repeated", "rule_id": dup, "session": sid, "data": {"is_correction": False}}])
        return notes
    rule = failures.rule_for(rec["command"], rec["kind"], cmd, store.root, sid, git_author(store.root))
    if not rule:
        return notes
    evs = [{"type": "resolution_verified", "rule_id": rule["id"], "session": sid,
            "data": {"rule": rule, "signature": rec["command"]}}]
    evs += [{"type": "rule_superseded", "rule_id": old, "session": sid, "data": {"new_id": rule["id"]}} for old in sup]
    store.commit(evs)
    notes.append("Learned from this failure: %s (kept in CLAUDE.md for next time)." % rule["instruction"])
    return notes


def on_post_tool(data, store):
    """Failure learning, then dependency propagation: a repository change re-evaluates only the rules that
    depend on it."""
    tool = data.get("tool_name") or ""
    notes = learn_outcome(data, store) if tool == "Bash" else []
    notes += propagate(data, store, tool)
    if notes:
        emit(data.get("hook_event_name") or "PostToolUse", "ProjectDNA: this affected project rules:\n"
             + "\n".join("- " + n for n in notes))


def propagate(data, store, tool):
    if not os.path.exists(store.state_path):
        return []
    ti = data.get("tool_input") or {}
    state = store.load_state()
    deps = state.get("deps", {})
    if not deps:
        return []
    keys, renames = [], {}
    if tool in EDIT_TOOLS:
        rel = guards.rel_path(store.root, ti.get("file_path") or ti.get("notebook_path") or "")
        if rel:
            keys.append("file:" + rel)
    elif tool == "Bash":
        try:
            with open(snapshot_path(store)) as f:
                old = json.load(f)
        except (OSError, ValueError):
            old = None
        new = revalidate.snapshot(store.root, deps)
        keys = revalidate.changed_keys(old, new) if old is not None else list(deps)
        save_cache(snapshot_path(store), new)
        renames = revalidate.git_renames(store.root)
        renames.update(revalidate.renames_in(ti.get("command") or "", store.root))
        keys += ["file:" + k for k in renames]
    ids = rules.dependents(state, keys)
    if not ids:
        return []
    notes = revalidate.check(store, state, rule_ids=ids, renames=renames, session=data.get("session_id") or "")
    if tool in EDIT_TOOLS or notes:
        write_snapshot(store, store.load_state())
    return notes


HANDLERS = {"UserPromptSubmit": on_user_prompt, "PreToolUse": on_pre_tool, "SessionStart": on_session_start,
            "PostToolUse": on_post_tool, "PostToolUseFailure": on_post_tool}


def main():
    if os.environ.get("PROJECTDNA_CHILD") == "1":
        return
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return
    handler = HANDLERS.get(event or data.get("hook_event_name"))
    if not handler:
        return
    store = Store(project_root(data))
    try:
        load_known(store.root)
        handler(data, store)
    except Exception as e:  # never break the session; log a sanitized trace
        try:
            store.ensure()
            with open(os.path.join(store.dir, "errors.log"), "a") as f:
                f.write(redact("%s %s: %s\n%s\n" % (rules.now_iso(), event, e, traceback.format_exc()[-1500:])))
        except Exception:
            pass


if __name__ == "__main__":
    main()
    sys.exit(0)
