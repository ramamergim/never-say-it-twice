"""Re-check expiry conditions and evidence; propagate repository changes to dependent rules.

- An expiry condition that is TRUE retires the rule (and its guard).
- Evidence that is FALSE because a path was renamed, and the rename was observed deterministically (an mv /
  git mv Claude ran, or a rename staged in git), is repaired: the rule's paths are rewritten to the new
  path, with a rule_repaired event that keeps the old text in history. Developer intent is unchanged.
- Other FALSE evidence (deleted file, unknown cause) marks the rule stale with the reason. A developer policy is never deleted for that:
  it stays, flagged, until the developer or an expiry condition says otherwise.
- Stale evidence that is TRUE again revalidates the rule.
- UNKNOWN (no git, no manifest, unreadable file) changes nothing.
"""
import os

from . import conditions, rules


def check(store, state, rule_ids=None, renames=None, session=""):
    """Re-evaluate the given rules (default: all live ones). Commits events, returns notes."""
    root = store.root
    tags = None
    evs, notes = [], []
    for rid, r in sorted(state.get("rules", {}).items()):
        if rule_ids is not None and rid not in rule_ids:
            continue
        if r.get("status") not in rules.LIVE:
            continue
        exp = (r.get("expires_when") or {}).get("condition")
        if exp:
            if exp["type"] == "git_tag_exists" and tags is None:
                tags = conditions.git_tags(root)
            if conditions.evaluate(exp, root, tags=tags if tags is not None else None) is True:
                reason = "its end condition is met: %s" % conditions.describe(exp)
                evs.append({"type": "rule_retired", "rule_id": rid, "session": session, "data": {"reason": reason}})
                notes.append("Retired: \"%s\" (%s)." % (r["instruction"], reason))
                continue
        results = [(a, conditions.evaluate(a, root)) for a in r.get("evidence") or []]
        failed = [a for a, v in results if v is False]
        mapping = _observed(failed, renames or {}, root)
        if mapping:
            patch = rules.repair_patch(r, mapping)
            if patch:
                reason = "; ".join("%s was renamed to %s" % kv for kv in sorted(mapping.items()))
                evs.append({"type": "rule_repaired", "rule_id": rid, "session": session,
                            "data": {"reason": reason, "renames": mapping, "patch": patch}})
                notes.append("Updated: \"%s\" now reads \"%s\" (%s)." % (
                    r["instruction"], patch.get("instruction", r["instruction"]), reason))
                r = dict(r, **{k: v for k, v in patch.items() if k in ("instruction", "evidence")})
                results = [(a, conditions.evaluate(a, root)) for a in r.get("evidence") or []]
                failed = [a for a, v in results if v is False]
        if failed and r["status"] == "active":
            reason = "; ".join(conditions.why_false(a, renames) for a in failed)
            evs.append({"type": "rule_marked_stale", "rule_id": rid, "session": session, "data": {"reason": reason}})
            notes.append("Stale: \"%s\" (%s). Ask the developer before relying on it." % (r["instruction"], reason))
        elif r["status"] == "stale" and results and all(v is True for _, v in results):
            evs.append({"type": "rule_revalidated", "rule_id": rid, "session": session, "data": {}})
            notes.append("Valid again: \"%s\"." % r["instruction"])
    if evs:
        store.commit(evs)
    return notes


def _observed(failed, renames, root):
    """{old: new} for failed path atoms whose rename was observed and whose new path exists."""
    out = {}
    for a in failed:
        p = a.get("path") if a["type"] == "file_exists" else a.get("file") if a["type"] == "json_field_matches" \
            else None
        new = rules._map_path(p, renames)
        if new and os.path.exists(os.path.join(root, new)):
            for old, nw in renames.items():
                if p == old or p.startswith(old.rstrip("/") + "/"):
                    out[old] = nw
    return out


def git_renames(root):
    """Renames staged in git ({old: new}), e.g. after `git mv` outside a session. {} if unknown."""
    import subprocess
    try:
        p = subprocess.run(["git", "-C", root, "status", "--porcelain=v1", "-z", "--untracked-files=no"],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if p.returncode != 0:
        return {}
    out, parts, i = {}, p.stdout.split("\0"), 0
    while i < len(parts):
        e = parts[i]
        if len(e) > 3 and e[0] == "R":
            if i + 1 < len(parts):
                out[parts[i + 1]] = e[3:]
            i += 2
            continue
        i += 1
    return out


# ---------------------------------------------------------------- cheap snapshot of indexed evidence keys
def snapshot(root, deps):
    snap = {}
    for key in deps:
        if key.startswith("file:"):
            p = os.path.join(root, key[5:])
            try:
                st = os.stat(p)
                snap[key] = [True, int(st.st_mtime_ns), st.st_size]
            except OSError:
                snap[key] = [False, 0, 0]
        elif key == "git:tags":
            tags = conditions.git_tags(root)
            snap[key] = sorted(tags) if tags is not None else None
    return snap


def changed_keys(old, new):
    return [k for k in new if old.get(k) != new.get(k)]


def renames_in(cmd, root):
    """{old_rel: new_rel} for mv / git mv in a shell command."""
    from . import guards
    out = {}
    for exe, args in guards.simple_commands(cmd or ""):
        if exe == "git" and args[:1] == ["mv"]:
            args = args[1:]
        elif exe != "mv":
            continue
        paths = [a for a in args if not a.startswith("-")]
        if len(paths) == 2:
            a, b = guards.rel_path(root, paths[0]), guards.rel_path(root, paths[1])
            if a and b:
                if os.path.isdir(os.path.join(root, b)):
                    b = b + "/" + os.path.basename(a)
                out[a] = b
    return out
