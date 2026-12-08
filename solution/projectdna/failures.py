"""Learn from what went wrong: a command that failed, followed in the same session by a related command that
worked, becomes a verified command rule ("Run X, not Y: Y fails here").

Deterministic, no model call. Only the commands themselves (sanitized) and a classified failure kind are kept:
never the command's output.
"""
import re

from . import conditions, guards, rules
from .sanitize import redact

WINDOW = 8  # a success counts as the fix only within this many Bash calls after the failure

# Commands that inspect rather than do: they never count as the fix for a failure.
_LOOK = {"ls", "cat", "head", "tail", "less", "more", "grep", "rg", "find", "echo", "printf", "pwd", "cd", "which",
         "type", "file", "wc", "sed", "awk", "stat", "tree", "env", "printenv", "true", "false", "test", "[",
         "command", "man", "diff", "sort", "uniq", "cut", "jq", "date", "whoami", "id", "uname", "sleep", "exit"}
_GIT_LOOK = {"status", "log", "diff", "show", "branch", "remote", "rev-parse", "ls-files", "config", "blame"}
_FILTERS = {"tail", "head", "grep", "tee", "less", "more", "cat", "sort", "uniq", "wc", "cut"}
_NOISE = {"run", "sh", "bash", "py", "js", "ts", "bin", "scripts", "script", "src", "x", "the", "and", "or", "c",
          "exec", "dev", "null", "usr", "local", "tmp", "v", "e", "m"}

_KINDS = [
    ("command not found", re.compile(r"command not found|not found: |No such file or directory.*(?:exec|spawn)|"
                                     r"is not recognized", re.I)),
    ("missing target or script", re.compile(r"No rule to make target|Missing script|no such task|"
                                            r"Unknown (?:command|script)|recipe .* not found|not a .* command", re.I)),
    ("missing module", re.compile(r"ModuleNotFoundError|Cannot find module|No module named|ImportError", re.I)),
    ("missing file", re.compile(r"No such file or directory|ENOENT|can't open file", re.I)),
    ("permission denied", re.compile(r"Permission denied|EACCES", re.I)),
    ("wrong usage", re.compile(r"usage:|unknown option|unrecognized (?:argument|option)|invalid option", re.I)),
]


def kind_of(error_text):
    """A short class for the failure. The text itself is not kept."""
    for name, rx in _KINDS:
        if rx.search(error_text or ""):
            return name
    m = re.match(r"\s*Exit code (\d+)", error_text or "")
    return "exit code %s" % m.group(1) if m else "failed"


def clean(cmd):
    """The command as worth repeating: no output filters (| tail), no 2>&1, whitespace squeezed."""
    c = " ".join((cmd or "").split())
    c = re.sub(r"\s*\d?>&\d", "", c)
    c = re.sub(r"\s*\|\s*(%s)\b[^|;&]*$" % "|".join(sorted(_FILTERS)), "", c)
    return c.strip()


def _pipes_to_filter(cmd):
    """True if the exit status could be a filter's (`x | tail`): then success says nothing about x."""
    return bool(re.search(r"\|\s*(%s)\b" % "|".join(sorted(_FILTERS)), cmd or "")) and "pipefail" not in cmd


def is_action(cmd):
    """False for commands that only look around (ls, cat, git status...)."""
    acts = []
    for exe, args in guards.simple_commands(cmd or ""):
        if exe in _LOOK:
            continue
        if exe == "git" and (not args or args[0] in _GIT_LOOK):
            continue
        acts.append(exe)
    return bool(acts)


def words(cmd):
    out = set()
    for exe, args in guards.simple_commands(cmd or ""):
        if exe in _LOOK or exe == "cd":
            continue
        for t in [exe] + [a for a in args if not a.startswith("-")]:
            for w in re.split(r"[^a-z0-9]+", t.lower()):
                if len(w) > 1 and w not in _NOISE and not w.isdigit():
                    out.add(w[:-1] if w.endswith("s") and len(w) > 4 else w)
    return out


# Task words that may be kept from a prompt (a fixed vocabulary: no other prompt text is stored).
PURPOSES = {"test", "spec", "pytest", "jest", "vitest", "unit", "e2e", "coverage", "build", "compile", "bundle",
            "lint", "format", "fmt", "typecheck", "check", "deploy", "release", "publish", "install", "migrate",
            "migration", "seed", "start", "serve", "server", "dev", "bench", "benchmark", "docs", "clean", "setup"}


def prompt_purpose(prompt):
    return sorted(words_of_text(prompt) & PURPOSES)


def words_of_text(text):
    out = set()
    for w in re.split(r"[^a-z0-9]+", (text or "").lower()):
        if len(w) > 1:
            out.add(w[:-1] if w.endswith("s") and len(w) > 4 else w)
    return out


def _exe(cmd):
    for exe, _ in guards.simple_commands(cmd or ""):
        if exe not in _LOOK:
            return exe
    return ""


def related(failed, worked, purpose=(), first_action=False):
    """Same purpose, not the same command. Either they share a meaningful word beyond a common executable
    (`npm test` / `pnpm test`, `pytest` / `uv run pytest`), or this is the first thing done after the
    failure and the failed command names the task the developer asked for (`make test` / `make check`
    after "run the tests")."""
    if clean(failed) == clean(worked):
        return set()
    shared = words(failed) & words(worked)
    if _exe(failed) == _exe(worked):
        shared.discard(_exe(failed))
    if shared:
        return shared
    if first_action:
        return words(failed) & set(purpose)
    return set()


def evidence_for(cmd, root):
    """What must stay true for the working command to keep working: its script file, or its make/npm target."""
    out = []
    for exe, args in guards.simple_commands(cmd or ""):
        if exe in _LOOK:
            continue
        first = cmd.split()[0] if cmd.split() else ""
        for t in [first] + list(args[:2]):
            rel = guards.rel_path(root, t) if ("/" in t or t.endswith((".sh", ".py"))) else None
            if rel and conditions.evaluate({"type": "file_exists", "path": rel}, root) is True:
                out.append({"type": "file_exists", "path": rel})
                break
        if not out:
            subs = [a for a in args if not a.startswith("-")]
            target = None
            if exe in ("make", "just", "task") and subs:
                target = subs[0]
            elif exe in ("npm", "pnpm", "yarn", "bun") and subs:
                target = subs[1] if subs[0] == "run" and len(subs) > 1 else subs[0]
            if target and conditions.script_exists(root, target) is True:
                out.append({"type": "package_script_exists", "name": target})
        if out:
            break
    return out


def rule_for(failed, kind, worked, root, session, author):
    f, w = clean(failed), clean(worked)
    d = {
        "instruction": "Run `%s`, not `%s`" % (w, f),
        "rationale": "`%s` failed here (%s); `%s` worked right after" % (f, kind, w),
        "author_kind": "verified_outcome",
        "category": "command",
        "evidence": evidence_for(w, root),
    }
    r = rules.make_rule(d, session=session, author=author, kind="verified_outcome")
    if r:
        r["verified"] = {"command": redact(w), "replaces": redact(f), "failure": kind}
    return r


def purpose_of(state, cmd):
    """Extra purpose words when a command we earlier verified now fails: the words of what it replaced."""
    out = set()
    for r in state.get("rules", {}).values():
        v = r.get("verified") or {}
        if r.get("status") in rules.LIVE and v.get("command") == clean(cmd):
            out |= words(v.get("replaces", ""))
    return sorted(out)


def on_failure(cache, cmd, error_text, purpose=()):
    """Remember a failed action command in the session cache. Returns the record (or None)."""
    if not is_action(cmd):
        return None
    rec = {"command": redact(clean(cmd))[:300], "kind": kind_of(error_text), "age": 0, "purpose": list(purpose)}
    fails = [x for x in cache.get("failures", []) if x["command"] != rec["command"]]
    cache["failures"] = (fails + [rec])[-5:]
    return rec


def on_success(cache, cmd):
    """Match a successful command to a recent related failure. Returns (failure_record, shared_words) or None.

    Every Bash call ages the pending failures; they expire after WINDOW calls.
    """
    fails = cache.get("failures", [])
    action = is_action(cmd)
    for x in fails:
        x["age"] += 1
        if action:
            x["actions"] = x.get("actions", 0) + 1
    cache["failures"] = [x for x in fails if x["age"] <= WINDOW]
    if not action or _pipes_to_filter(cmd):
        return None
    for x in reversed(cache["failures"]):
        shared = related(x["command"], cmd, cache.get("purpose", []), x.get("actions") == 1)
        if not shared and x.get("purpose") and clean(x["command"]) != clean(cmd):
            shared = set(x["purpose"]) & words(cmd)
        if shared:
            cache["failures"].remove(x)
            return x, shared
    return None


def existing(state, worked, failed):
    """(duplicate_id, ids_to_supersede): a live rule already saying this, and live rules this one corrects."""
    dup, sup = None, []
    w, f = clean(worked), clean(failed)
    for rid, r in state.get("rules", {}).items():
        v = r.get("verified") or {}
        if r.get("status") not in rules.LIVE or not v:
            continue
        if v.get("command") == w:
            dup = rid
        elif v.get("command") == f or (v.get("replaces") == f and v.get("command") != w):
            sup.append(rid)
    return dup, sup
