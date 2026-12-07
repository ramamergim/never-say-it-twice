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
