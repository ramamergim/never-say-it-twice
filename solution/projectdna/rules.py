"""Rule records, validation, and the event reducer that turns events.jsonl into state.

State is never edited directly: it is always reduce(events). That keeps history and provenance in one place.
"""
import datetime
import fnmatch
import os
import re

from . import conditions
from .sanitize import redact, redact_obj

EVENT_TYPES = (
    "rule_added", "rule_superseded", "rule_retired", "rule_marked_stale", "rule_revalidated",
    "rule_repeated", "violation_attempted", "violation_blocked", "guard_escalated", "rule_repaired",
    "failure_observed", "resolution_verified",
)
SOURCE_KINDS = ("explicit_user", "accepted_proposal", "verified_outcome", "inferred", "existing_instruction")
STATUSES = ("active", "stale", "retired", "superseded")
GUARD_TYPES = ("command", "path_protect")
LIVE = ("active", "stale")  # statuses that still show up in projections

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.+:@/-]{1,80}$")


def today():
    return datetime.date.today().isoformat()


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id(prefix="r"):
    return "%s-%s" % (prefix, os.urandom(4).hex())


def _text(v, limit=400):
    if not isinstance(v, str):
        return ""
    v = " ".join(v.split())
    return redact(v[:limit])


def _str_list(v, limit=20):
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    return [x.strip() for x in v if isinstance(x, str) and x.strip()][:limit]


def validate_guard(g):
    """Return a cleaned guard or None. Guards are declarative: no generated code."""
    if not isinstance(g, dict) or g.get("type") not in GUARD_TYPES:
        return None
    cfg = g.get("config") if isinstance(g.get("config"), dict) else {}
    out = {"type": g["type"], "mode": g.get("mode") if g.get("mode") in ("advisory", "enforce") else "advisory",
           "alternative": _text(g.get("alternative"), 200)}
    if g["type"] == "command":
        exe = cfg.get("executable")
        if not isinstance(exe, str) or not _TOKEN_RE.match(exe.strip()) or "/" in exe.strip():
            return None
        subs = [s for s in _str_list(cfg.get("subcommands")) if _TOKEN_RE.match(s) and not s.startswith("-")]
        flags = [f for f in _str_list(cfg.get("flags")) if re.match(r"^--?[A-Za-z0-9][A-Za-z0-9-]*$", f)]
        out["config"] = {"executable": exe.strip(), "subcommands": subs, "flags": flags}
    else:
        globs = []
        for gl in _str_list(cfg.get("globs")):
            n = conditions.norm_path(gl)
            if n:
                globs.append(n)
        if not globs:
            return None
        out["config"] = {"globs": globs}
    tests = g.get("tests") if isinstance(g.get("tests"), dict) else {}
    out["tests"] = {"block": _str_list(tests.get("block"), 8), "allow": _str_list(tests.get("allow"), 8)}
    return out


_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "it", "is", "are", "be", "to", "of", "and", "or", "in", "on", "for", "this", "that",
         "we", "our", "so", "its", "it's", "was", "were", "has", "have"}


def _words(s):
    return [w for w in _WORD.findall((s or "").lower()) if w not in _STOP]


def strip_reason(instruction, rationale):
    """Say the reason once: drop clauses of the instruction that only restate the rationale."""
    rat = set(_words(rationale))
    if not rat or not instruction:
        return instruction
    def restates(clause):
        w = _words(clause)
        return len(w) >= 2 and sum(1 for x in w if x in rat) >= 0.7 * len(w)
    # "..., because X" / "... since X" / "... as X"
    m = re.search(r"[,;]?\s+\b(because|since|as|so that|given that)\b\s+((?:[^.;]|\.(?=\S))*)", instruction, re.I)
    if m and restates(m.group(2)):
        instruction = (instruction[:m.start()] + instruction[m.end():]).strip()
    parts = re.split(r"(?<=[.;])\s+", instruction)
    kept = [p for p in parts if not restates(p.rstrip(".;"))]
    out = " ".join(kept).strip() if kept else instruction
    out = re.sub(r"[;,]\s*$", "", out).strip()
    out = re.sub(r";\s*(?=[A-Z])", ". ", out)
    return out or instruction


def make_rule(d, session="", author="", kind="explicit_user"):
    """Build a validated rule record from a loose dict. Returns None if it has no usable instruction.

    Missing rationale or author stay empty: never invented.
    """
    if not isinstance(d, dict):
        return None
    instruction = _text(d.get("instruction"), 300)
    if len(instruction) < 4:
        return None
    src = d.get("source") if isinstance(d.get("source"), dict) else {}
    k = src.get("kind") or d.get("author_kind") or kind
    if k not in SOURCE_KINDS:
        k = "inferred"
    scope_paths = []
    raw_scope = d.get("scope") if isinstance(d.get("scope"), dict) else {}
    for p in _str_list(raw_scope.get("paths", d.get("scope_paths"))):
        n = conditions.norm_path(p)
        if n:
            scope_paths.append(n)
    exp = d.get("expires_when")
    if isinstance(exp, dict) and "condition" in exp:
        exp = exp["condition"]
    exp = conditions.validate_atom(exp) if exp else None
    evidence = [a for a in (conditions.validate_atom(x) for x in (d.get("evidence") or [])) if a]
    guard = validate_guard(d.get("guard")) if d.get("guard") else None
    rationale = _text(d.get("rationale"), 300)
    instruction = strip_reason(instruction, rationale)
    rule = {
        "id": d.get("id") if isinstance(d.get("id"), str) and d.get("id") else new_id(),
        "instruction": instruction,
        "rationale": rationale,
        "source": {
            "author": _text(src.get("author", author), 80),
            "kind": k,
            "session": _text(src.get("session", session), 80),
            "at": _text(src.get("at"), 40) or today(),
            "origin": _text(src.get("origin"), 200),  # e.g. "CLAUDE.md line 4" for imported rules
        },
        "scope": {"paths": scope_paths, "global": not scope_paths},
        "expires_when": {"condition": exp} if exp else None,
        "evidence": evidence,
        "guard": guard,
        "status": "active",
        "stale_reason": "",
        "superseded_by": None,
        "supersedes": _str_list(d.get("supersedes")),
        "derived_from": _str_list(d.get("derived_from")),
        "conflicts_with": _str_list(d.get("conflicts_with")),
        "category": d.get("category") if d.get("category") in ("policy", "command") else "policy",
        "stats": {"delivered": 0, "complied": 0, "attempts": 0, "blocked": 0, "corrections": 0},
    }
    return redact_obj(rule)


def empty_state():
    return {"rules": {}, "deps": {}, "failures": {}, "event_count": 0, "updated_at": ""}


def _apply(state, ev):
    t, data = ev.get("type"), ev.get("data") or {}
    rules = state["rules"]
    rid = ev.get("rule_id")
    r = rules.get(rid) if rid else None
    if t in ("rule_added", "resolution_verified"):
        rule = data.get("rule")
        if isinstance(rule, dict) and rule.get("id"):
            rules[rule["id"]] = rule
    elif t == "rule_superseded" and r:
        r["status"] = "superseded"
        r["superseded_by"] = data.get("new_id")
        if r.get("guard"):
            r["guard"]["mode"] = "off"
    elif t == "rule_retired" and r:
        r["status"] = "retired"
        r["retired_reason"] = data.get("reason", "")
        if r.get("guard"):
            r["guard"]["mode"] = "off"
    elif t == "rule_marked_stale" and r and r["status"] == "active":
        r["status"] = "stale"
        r["stale_reason"] = data.get("reason", "")
    elif t == "rule_revalidated" and r and r["status"] == "stale":
        r["status"] = "active"
        r["stale_reason"] = ""
    elif t == "rule_repaired" and r and r["status"] in LIVE:
        patch = data.get("patch") or {}
        old = {k: r.get(k) for k in ("instruction", "rationale", "evidence", "expires_when", "scope")}
        r.setdefault("history", []).append({"at": ev.get("at", ""), "event": "repaired",
                                            "reason": data.get("reason", ""), "before": old})
        for k in ("instruction", "rationale", "evidence", "expires_when", "scope"):
            if k in patch:
                r[k] = patch[k]
        if r.get("guard") and "guard_config" in patch:
            r["guard"]["config"] = patch["guard_config"]
        if r.get("guard") and "guard_alternative" in patch:
            r["guard"]["alternative"] = patch["guard_alternative"]
    elif t == "rule_repeated" and r:
        if data.get("is_correction"):
            r["stats"]["corrections"] += 1
    elif t == "violation_attempted" and r:
        r["stats"]["attempts"] += 1
    elif t == "violation_blocked" and r:
        r["stats"]["blocked"] += 1
    elif t == "guard_escalated" and r and r.get("guard"):
        r["guard"]["mode"] = "enforce"
    elif t == "failure_observed":
        sig = data.get("signature")
        if sig:
            f = state["failures"].setdefault(sig, {"count": 0, "first_at": ev.get("at"), "resolved_by": None})
            f["count"] += 1
            f["last_at"] = ev.get("at")
            for k in ("executable", "subcommand", "cwd", "kind"):
                if data.get(k):
                    f[k] = data[k]
    if t == "resolution_verified" and data.get("signature") in state["failures"]:
        state["failures"][data["signature"]]["resolved_by"] = (data.get("rule") or {}).get("id")


def build_deps(rules):
    """Reverse dependency index: evidence key -> [rule ids], for rules that are still live."""
    deps = {}
    for rid, r in sorted(rules.items()):
        if r.get("status") not in LIVE:
            continue
        atoms = list(r.get("evidence") or [])
        if r.get("expires_when"):
            atoms.append(r["expires_when"]["condition"])
        for a in atoms:
            for key in conditions.atom_keys(a):
                lst = deps.setdefault(key, [])
                if rid not in lst:
                    lst.append(rid)
    return deps


def reduce(events):
    state = empty_state()
    for ev in events:
        if ev.get("type") in EVENT_TYPES:
            _apply(state, ev)
            state["updated_at"] = ev.get("at", "")
    state["event_count"] = len(events)
    state["deps"] = build_deps(state["rules"])
    return state


def dependents(state, keys):
    """Rule ids that depend on any of the given evidence keys."""
    out = []
    for k in keys:
        for rid in state.get("deps", {}).get(k, []):
            if rid not in out:
                out.append(rid)
    return out


def scope_matches(rule, rel_path):
    """True if a project-relative path falls inside the rule's scope globs (dir prefixes count)."""
    rel_path = conditions.norm_path(rel_path)
    if not rel_path:
        return False
    for g in rule.get("scope", {}).get("paths", []):
        if fnmatch.fnmatchcase(rel_path, g):
            return True
        base = g.rstrip("/")
        for suffix in ("/**", "/*"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
        if not any(c in base for c in "*?[") and (rel_path == base or rel_path.startswith(base + "/")):
            return True
    return False


# ---------------------------------------------------------------- verified instruction repair
def _map_path(p, mapping):
    """New path for p under an observed rename (exact file, or anything inside a renamed directory)."""
    if not p:
        return None
    for old, new in mapping.items():
        if p == old:
            return new
        if p.startswith(old.rstrip("/") + "/"):
            return new.rstrip("/") + p[len(old.rstrip("/")):]
    return None


def _replace_paths(text, mapping):
    if not text:
        return text
    for old, new in sorted(mapping.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(r"(?<![\w/.-])(\./)?" + re.escape(old) + r"(?![\w-])", lambda m: (m.group(1) or "") + new, text)
        ob, nb = os.path.basename(old), os.path.basename(new)
        if ob != nb and os.path.dirname(old) == os.path.dirname(new) and "." in ob:
            text = re.sub(r"(?<![\w/.-])" + re.escape(ob) + r"(?![\w-])", nb, text)
    return text


def _map_atom(a, mapping):
    if not a:
        return a
    a = dict(a)
    for k in ("path", "file"):
        if k in a:
            a[k] = _map_path(a[k], mapping) or a[k]
    return a


def repair_patch(rule, mapping):
    """Fields of the rule rewritten for observed renames {old: new}. The developer's intent is unchanged;
    only the path facts in it are. Returns {} when nothing in the rule refers to a renamed path."""
    patch = {}
    for k in ("instruction", "rationale"):
        v = _replace_paths(rule.get(k) or "", mapping)
        if v != (rule.get(k) or ""):
            patch[k] = v
    ev = [_map_atom(a, mapping) for a in rule.get("evidence") or []]
    if ev != (rule.get("evidence") or []):
        patch["evidence"] = ev
    exp = (rule.get("expires_when") or {}).get("condition")
    if exp and _map_atom(exp, mapping) != exp:
        patch["expires_when"] = {"condition": _map_atom(exp, mapping)}
    paths = (rule.get("scope") or {}).get("paths") or []
    np = [_map_path(p, mapping) or p for p in paths]
    if np != paths:
        patch["scope"] = {"paths": np, "global": not np}
    g = rule.get("guard") or {}
    if g.get("type") == "path_protect":
        globs = g["config"].get("globs", [])
        ng = [_map_path(x, mapping) or x for x in globs]
        if ng != globs:
            patch["guard_config"] = dict(g["config"], globs=ng)
    if g.get("alternative"):
        alt = _replace_paths(g["alternative"], mapping)
        if alt != g["alternative"]:
            patch["guard_alternative"] = alt
    return redact_obj(patch)
