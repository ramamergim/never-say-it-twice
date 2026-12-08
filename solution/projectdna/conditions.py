"""Condition / evidence atoms: a closed set. Each atom is a small dict, e.g.

    {"type": "file_exists", "path": "scripts/test.sh"}
    {"type": "git_tag_exists", "pattern": "v2.4*"}
    {"type": "json_field_matches", "file": "package.json", "field": "engines.node", "pattern": "^20"}
    {"type": "package_script_exists", "name": "test"}
    {"type": "date_after", "date": "2027-01-31"}

This module validates atoms and maps them to evidence keys for the reverse dependency index.
(Evaluation is added in a later phase.)
"""
import posixpath
import re

ATOM_ARGS = {
    "git_tag_exists": ("pattern",),
    "file_exists": ("path",),
    "file_missing": ("path",),
    "json_field_matches": ("file", "field", "pattern"),
    "package_script_exists": ("name",),
    "date_after": ("date",),
}

# Files that can define a "package script" (cheap to read).
SCRIPT_FILES = ("package.json", "Makefile", "makefile", "justfile", "pyproject.toml", "composer.json", "Taskfile.yml")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def norm_path(p):
    """Normalize a project-relative path: posix, no ./, no leading /. Returns None if it escapes the project."""
    if not isinstance(p, str):
        return None
    p = p.strip().replace("\\", "/")
    if not p:
        return None
    while p.startswith("./"):
        p = p[2:]
    if p.startswith("/"):
        return None
    n = posixpath.normpath(p)
    if n == "." or n.startswith("../") or n == "..":
        return None
    return n


def validate_atom(a):
    """Return a cleaned atom dict, or None if invalid."""
    if not isinstance(a, dict):
        return None
    t = a.get("type")
    if t not in ATOM_ARGS:
        return None
    out = {"type": t}
    for arg in ATOM_ARGS[t]:
        v = a.get(arg)
        if not isinstance(v, str) or not v.strip() or len(v) > 300:
            return None
        out[arg] = v.strip()
    if t in ("file_exists", "file_missing"):
        out["path"] = norm_path(out["path"])
        if not out["path"]:
            return None
    if t == "json_field_matches":
        out["file"] = norm_path(out["file"])
        if not out["file"]:
            return None
        try:
            re.compile(out["pattern"])
        except re.error:
            return None
    if t == "date_after" and not _DATE_RE.match(out["date"]):
        return None
    return out


def atom_keys(a):
    """Evidence keys an atom depends on. A change to any of these re-evaluates the atom."""
    t = a["type"]
    if t in ("file_exists", "file_missing"):
        return ["file:" + a["path"]]
    if t == "json_field_matches":
        return ["file:" + a["file"]]
    if t == "git_tag_exists":
        return ["git:tags"]
    if t == "package_script_exists":
        return ["script:" + a["name"]] + ["file:" + f for f in SCRIPT_FILES]
    if t == "date_after":
        return ["date"]
    return []


def describe(a):
    """Plain-English text for an atom, used in projections and messages."""
    t = a["type"]
    if t == "git_tag_exists":
        return "a git tag matching %s exists" % a["pattern"]
    if t == "file_exists":
        return "%s exists" % a["path"]
    if t == "file_missing":
        return "%s is gone" % a["path"]
    if t == "json_field_matches":
        return "%s field %s matches %s" % (a["file"], a["field"], a["pattern"])
    if t == "package_script_exists":
        return "a %s script/target exists" % a["name"]
    if t == "date_after":
        return "it is after %s" % a["date"]
    return t


# ---------------------------------------------------------------- evaluation (three-valued)
# True / False / None (UNKNOWN). UNKNOWN never retires and never marks stale.
import datetime as _dt  # noqa: E402
import fnmatch as _fn  # noqa: E402
import json as _json  # noqa: E402
import os as _os  # noqa: E402
import subprocess as _sp  # noqa: E402


def git_tags(root):
    """List of tags, or None if this is not a git repo / git is unavailable."""
    try:
        p = _sp.run(["git", "-C", root, "tag", "-l"], capture_output=True, text=True, timeout=5)
    except (OSError, _sp.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    return [t.strip() for t in p.stdout.splitlines() if t.strip()]


def _json_field(data, field):
    cur = data
    for part in field.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None, False
    return cur, True


def _read(root, rel, limit=500000):
    p = _os.path.join(root, rel)
    if not _os.path.isfile(p):
        return None
    try:
        with open(p, "r", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return None


def script_exists(root, name):
    """True/False if a manifest that can define scripts exists; None if there is none to look at."""
    looked = False
    pkg = _read(root, "package.json")
    if pkg is not None:
        looked = True
        try:
            if name in (_json.loads(pkg).get("scripts") or {}):
                return True
        except (ValueError, AttributeError):
            pass
    for mf in ("Makefile", "makefile", "justfile"):
        t = _read(root, mf)
        if t is not None:
            looked = True
            if re.search(r"(?m)^%s\s*:(?!=)" % re.escape(name), t):
                return True
    comp = _read(root, "composer.json")
    if comp is not None:
        looked = True
        try:
            if name in (_json.loads(comp).get("scripts") or {}):
                return True
        except (ValueError, AttributeError):
            pass
    py = _read(root, "pyproject.toml")
    if py is not None:
        looked = True
        if re.search(r"(?ms)^\[(?:project\.scripts|tool\.poetry\.scripts|tool\.pdm\.scripts|tool\.taskipy\.tasks|"
                     r"tool\.poe\.tasks)\][^\[]*?^\s*\"?%s\"?\s*=" % re.escape(name), py):
            return True
    tf = _read(root, "Taskfile.yml")
    if tf is not None:
        looked = True
        if re.search(r"(?m)^\s{2}%s\s*:" % re.escape(name), tf):
            return True
    return False if looked else None


def evaluate(atom, root, today=None, tags=None):
    """Three-valued check of one atom against the project at root."""
    try:
        t = atom["type"]
        if t == "file_exists":
            return _os.path.exists(_os.path.join(root, atom["path"]))
        if t == "file_missing":
            return not _os.path.exists(_os.path.join(root, atom["path"]))
        if t == "git_tag_exists":
            tags = git_tags(root) if tags is None else tags
            if tags is None:
                return None
            return any(_fn.fnmatchcase(x, atom["pattern"]) for x in tags)
        if t == "json_field_matches":
            raw = _read(root, atom["file"])
            if raw is None:
                return None
            try:
                val, found = _json_field(_json.loads(raw), atom["field"])
            except ValueError:
                return None
            if not found:
                return False
            sval = val if isinstance(val, str) else _json.dumps(val)
            return re.search(atom["pattern"], sval) is not None
        if t == "package_script_exists":
            return script_exists(root, atom["name"])
        if t == "date_after":
            today = today or _dt.date.today().isoformat()
            return today > atom["date"]
    except (KeyError, re.error, OSError):
        return None
    return None


def why_false(atom, renames=None):
    """Plain reason an evidence atom no longer holds ("scripts/test.sh was renamed to scripts/run.sh")."""
    renames = renames or {}
    t = atom["type"]
    if t == "file_exists":
        if atom["path"] in renames:
            return "%s was renamed to %s" % (atom["path"], renames[atom["path"]])
        return "%s no longer exists" % atom["path"]
    if t == "file_missing":
        return "%s exists again" % atom["path"]
    if t == "package_script_exists":
        return "no %s script/target is defined any more" % atom["name"]
    if t == "json_field_matches":
        return "%s field %s no longer matches %s" % (atom["file"], atom["field"], atom["pattern"])
    if t == "git_tag_exists":
        return "no git tag matches %s" % atom["pattern"]
    return describe(atom) + " is no longer true"
