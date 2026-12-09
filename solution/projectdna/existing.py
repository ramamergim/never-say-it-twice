"""Instructions the developer already wrote: CLAUDE.md (outside our block), .claude/CLAUDE.md and
.claude/rules/*.md files that are not ours.

They are imported as `existing_instruction` rules, never projected (the file already says them), so the
extraction model can recognize a new decision as a duplicate of a written line, or as a change to it. When a
new decision replaces or ends a written line, that exact line is removed from the developer's file (with the
old text kept in history), so the file never holds two lines that contradict each other.
"""
import hashlib
import os
import re

from . import conditions, guards, project, rules
from .sanitize import redact

MAX_PER_FILE = 60
MAX_TOTAL = 120
_BULLET = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+(.*\S)\s*$")


def sources(root):
    out = []
    for rel in ("CLAUDE.md", ".claude/CLAUDE.md"):
        if os.path.isfile(os.path.join(root, rel)):
            out.append(rel)
    d = os.path.join(root, ".claude", "rules")
    if os.path.isdir(d):
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".md"):
                out.append(".claude/rules/" + fn)
    return out


def _frontmatter_paths(lines):
    """(paths, index of the first body line) from a `paths:` YAML frontmatter, if any."""
    if not lines or lines[0].strip() != "---":
        return [], 0
    paths, i, in_paths = [], 1, False
    while i < len(lines) and lines[i].strip() != "---":
        ln = lines[i]
        m = re.match(r"^paths:\s*(.*)$", ln)
        if m:
            in_paths = True
            inline = m.group(1).strip()
            if inline.startswith("["):
                paths += [p.strip().strip("'\"") for p in inline.strip("[]").split(",") if p.strip()]
                in_paths = False
            elif inline:
                paths.append(inline.strip("'\""))
                in_paths = False
        elif in_paths and re.match(r"^\s*-\s+", ln):
            paths.append(ln.strip()[1:].strip().strip("'\""))
        elif not ln.startswith(" "):
            in_paths = False
        i += 1
    return [n for n in (conditions.norm_path(p) for p in paths) if n], i + 1


def parse(text):
    """[(line_number, instruction_text, raw_line)] for instruction-like lines, plus scope paths.

    Bullets and plain sentences count; headings, code blocks, HTML comments, tables, frontmatter and the
    ProjectDNA block do not.
    """
    lines = text.splitlines()
    scope, start = _frontmatter_paths(lines)
    out, in_code, in_block = [], False, False
    for i in range(start, len(lines)):
        ln = lines[i]
        s = ln.strip()
        if s.startswith(project.START):
            in_block = True
        if in_block:
            if s.startswith(project.END):
                in_block = False
            continue
        if s.startswith("```") or s.startswith("~~~"):
            in_code = not in_code
            continue
        if in_code or not s or s.startswith(("#", "<", "|", ">")) or s in ("---", "***"):
            continue
        m = _BULLET.match(ln)
        t = m.group(1) if m else s
        t = re.sub(r"\s+", " ", t).strip()
        if len(t.split()) < 3 or len(t) > 400:
            continue
        out.append((i + 1, t, ln))
    return out, scope


# Written restrictions that name a command or a directory get a deterministic guard (no model call). It starts as
# a reminder; the existing escalation blocks the second violation. Only plain, unconditional forms: a line with a
# condition ("until", "unless", ...) is left without a guard rather than enforced forever.
_COND = re.compile(r"\b(until|unless|except|before|after|when|if|only)\b", re.I)
_CMD_FORMS = [
    re.compile(r"\b(?:never|don'?t|do not|avoid|no)\s+(?:use|run|call|invoke)?\s*`([^`]{1,80})`", re.I),
    re.compile(r"\binstead of\s+`([^`]{1,80})`", re.I),
    re.compile(r"\bnot\s+`([^`]{1,80})`", re.I),
    re.compile(r"^(?:use|run)\s+\S+(?:\s+\S+){0,3}?,?\s+(?:not|never)\s+([a-z][\w+-]*(?:\.[\w+-]+)*)\s*(?:[.;,]|$)", re.I),
    re.compile(r"\bnever\s+(?:use|run)\s+([a-z][\w+-]*(?:\.[\w+-]+)*)\s*(?:[.;,]|$)", re.I),
]
_PATH_FORM = re.compile(r"\b(?:never|don'?t|do not)\s+(?:change|edit|modify|touch)\s+(?:anything\s+in\s+|files\s+in\s+)?"
                        r"`?([\w.-]+(?:/[\w.-]+)*/)`?", re.I)


def derive_guard(text):
    """An advisory guard for a written restriction, or None. Self-tested like every other guard."""
    if _COND.search(text):
        return None
    g = None
    m = _PATH_FORM.search(text)
    if m:
        base = conditions.norm_path(m.group(1).rstrip("/"))
        if base:
            g = {"type": "path_protect", "config": {"globs": [base + "/**"]}}
    if g is None:
        for form in _CMD_FORMS:
            m = form.search(text)
            if not m:
                continue
            toks = m.group(1).strip().split()
            if not toks or not rules._TOKEN_RE.match(toks[0]) or "/" in toks[0]:
                continue
            subs = [t for t in toks[1:2] if not t.startswith("-") and rules._TOKEN_RE.match(t)]
            flags = [t for t in toks[1:] if t.startswith("-")][:2]
            g = {"type": "command", "config": {"executable": toks[0], "subcommands": subs, "flags": flags}}
            break
    g = rules.validate_guard(g) if g else None
    if not g or guards.self_test(g):
        return None
    g["mode"] = "advisory"
    return g


def rule_id(rel, text):
    return "x-" + hashlib.sha1(("%s\n%s" % (rel, " ".join(text.lower().split()))).encode()).hexdigest()[:10]


def sync(store, state, session=""):
    """Import new written lines, and retire imported ones that are gone from their file. Returns notes."""
    root = store.root
    rs = state.get("rules", {})
    seen, evs, total = set(), [], 0
    for rel in sources(root):
        try:
            with open(os.path.join(root, rel), errors="replace") as f:
                text = f.read(400000)
        except OSError:
            continue
        if rel.startswith(".claude/rules/") and project.RULE_MARK in text:
            continue
        items, scope = parse(text)
        for n, t, _raw in items[:MAX_PER_FILE]:
            if total >= MAX_TOTAL:
                break
            total += 1
            rid = rule_id(rel, t)
            seen.add(rid)
            if rid in rs and rs[rid]["status"] in rules.LIVE:
                continue
            r = rules.make_rule({"id": rid, "instruction": t, "scope_paths": scope,
                                 "source": {"kind": "existing_instruction", "author": "", "session": session,
                                            "origin": "%s line %d" % (rel, n)}})
            if r:
                r["instruction"] = redact(t[:400])  # keep the written text exactly (no reason stripping)
                r["written"] = {"file": rel}
                r["guard"] = derive_guard(t)
                evs.append({"type": "rule_added", "rule_id": rid, "session": session, "data": {"rule": r}})
    for rid, r in rs.items():
        if r["source"]["kind"] == "existing_instruction" and r["status"] in rules.LIVE and rid not in seen:
            evs.append({"type": "rule_retired", "rule_id": rid, "session": session,
                        "data": {"reason": "no longer written in %s" % (r.get("written") or {}).get("file", "its file")}})
    if evs:
        store.commit(evs)
    return []


def _heading_level(line):
    m = re.match(r"^(#{1,6})\s", line)
    return len(m.group(1)) if m else 0


def _drop_empty_heading(lines, at):
    """After removing the line at index `at`: if the heading above it now has no content before the next heading of
    the same or a higher level (or our block, or the end), remove that heading and one blank line after it."""
    h = at - 1
    while h >= 0 and not lines[h].strip():
        h -= 1
    if h < 0 or not _heading_level(lines[h]):
        return lines
    level = _heading_level(lines[h])
    for ln in lines[h + 1:]:
        s = ln.strip()
        if not s:
            continue
        lv = _heading_level(ln)
        if s.startswith(project.START) or (lv and lv <= level):
            break
        return lines  # the section still has content (or a sub-heading)
    end = h + 1
    while end < len(lines) and not lines[end].strip() and end - h <= 1:
        end += 1
    return lines[:h] + lines[end:]


def remove_line(root, rule):
    """Remove the written line behind an imported rule from its file. Returns the removed line or None.

    Only when exactly one line outside our block carries that text; never anything else.
    """
    rel = (rule.get("written") or {}).get("file")
    if not rel:
        return None
    path = os.path.join(root, rel)
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return None
    items, _ = parse(text)
    hits = [(n, raw) for n, t, raw in items if rule_id(rel, t) == rule["id"]]
    if len(hits) != 1:
        return None
    n, raw = hits[0]
    lines = text.split("\n")
    if n - 1 >= len(lines) or lines[n - 1] != raw:
        return None
    del lines[n - 1]
    lines = _drop_empty_heading(lines, n - 1)
    tmp = path + ".pdna.tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines))
    os.replace(tmp, path)
    return raw.strip()
