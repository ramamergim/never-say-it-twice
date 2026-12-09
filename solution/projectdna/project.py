"""Projection: write what the plugin knows into the files Claude Code reads on its own.

- Root CLAUDE.md: one managed block between START/END markers, global rules only. Text outside is never touched.
- Scoped rules: .claude/rules/projectdna-<scope>.md with `paths:` frontmatter (Claude Code loads these only
  when it works on a matching file).
- Retired and superseded rules never appear. Everything is regenerated from state each time (idempotent).
"""
import os
import re

from . import conditions
from .sanitize import redact

START = "<!-- projectdna:start -->"
END = "<!-- projectdna:end -->"
RULES_DIR = os.path.join(".claude", "rules")
RULE_PREFIX = "projectdna-"
RULE_MARK = "<!-- projectdna:managed -->"

_KIND_LABEL = {
    "explicit_user": "developer, said in session",
    "accepted_proposal": "developer, accepted a proposal",
    "verified_outcome": "observed: a command failed, then this worked",
    "inferred": "inferred from the session",
    "existing_instruction": "developer, written in the project's instructions",
}


def _sentence(s):
    s = (s or "").strip()
    if s and s[-1] not in ".!?":
        s += "."
    return s


def scope_text(rule):
    paths = rule.get("scope", {}).get("paths") or []
    return ", ".join(paths) if paths else "whole repo"


def render_rule(rule):
    """One bullet: instruction, why, source, where it applies, when it ends."""
    src = rule.get("source", {})
    who = _KIND_LABEL.get(src.get("kind"), src.get("kind") or "unknown")
    if src.get("author"):
        who = "%s (%s)" % (src["author"], who)
    parts = ["- " + _sentence(rule["instruction"])]
    parts.append("Why: " + (_sentence(rule.get("rationale")) or "not stated."))
    parts.append("Source: %s, %s." % (who, (src.get("at") or "")[:10] or "date unknown"))
    parts.append("Applies: %s." % scope_text(rule))
    exp = rule.get("expires_when")
    if exp and exp.get("condition"):
        parts.append("Ends when: %s." % conditions.describe(exp["condition"]))
    g = rule.get("guard")
    if g and g.get("mode") == "enforce":
        parts.append("Enforced: the action is blocked.")
    if rule.get("status") == "stale":
        parts.insert(0, "- [STALE: %s. Check with the developer before relying on this.]"
                     % (rule.get("stale_reason") or "its evidence changed").rstrip("."))
        parts[1] = parts[1][2:]  # the instruction follows the flag on the same bullet
    parts.append("(id %s)" % rule["id"])
    return redact(" ".join(parts))


def _live(state):
    """Projectable rules: active or stale, not imported, de-duplicated by instruction text within one scope."""
    seen, out = set(), []
    for r in sorted(state.get("rules", {}).values(), key=lambda r: (r.get("source", {}).get("at", ""), r["id"])):
        if r.get("status") not in ("active", "stale"):
            continue
        if r.get("source", {}).get("kind") == "existing_instruction":
            continue
        # same text under different scopes is different knowledge: keep one per (text, scope)
        key = (" ".join(r["instruction"].lower().split()), tuple(sorted(r.get("scope", {}).get("paths") or [])))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def render_block(state):
    """The managed CLAUDE.md block, or "" when there is nothing to say."""
    live = [r for r in _live(state) if not r.get("scope", {}).get("paths")]
    policies = [r for r in live if r.get("category") != "command"]
    commands = [r for r in live if r.get("category") == "command"]
    if not policies and not commands:
        return ""
    lines = [START, "## Project rules (kept by ProjectDNA)",
             "Learned while working. Replaced, not appended, when they change. History: .projectdna/events.jsonl.", ""]
    lines += [render_rule(r) for r in policies]
    if commands:
        if policies:
            lines.append("")
        lines.append("### Verified commands")
        lines += [render_rule(r) for r in commands]
    lines.append(END)
    return "\n".join(lines)


def splice_block(text, block):
    """Replace the managed block in text (or add/remove it). Text outside the markers is kept byte for byte."""
    s, e = text.find(START), text.find(END)
    if s != -1 and e != -1 and e > s:
        before, after = text[:s], text[e + len(END):]
        if block:
            return before + block + after
        # removing: also drop the blank line we added before the block
        before = before[:-1] if before.endswith("\n\n") else before
        after = after[1:] if after.startswith("\n") else after
        return before + after
    if not block:
        return text
    if not text:
        return block + "\n"
    sep = "" if text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    return text + sep + block + "\n"


def _scope_slug(paths):
    s = "-".join(paths)
    s = re.sub(r"[*?\[\]{}]+", "", s)
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()
    return (s or "scope")[:60]


def render_rule_files(state):
    """{filename: content} for every scope group of live scoped rules."""
    groups = {}
    for r in _live(state):
        paths = tuple(r.get("scope", {}).get("paths") or [])
        if paths:
            groups.setdefault(paths, []).append(r)
    files = {}
    for paths, rs in sorted(groups.items()):
        name = RULE_PREFIX + _scope_slug(paths) + ".md"
        fm = ["---", "paths:"] + ['  - "%s"' % p.replace('"', "") for p in paths] + ["---"]
        body = [RULE_MARK,
                "# Rules for %s (kept by ProjectDNA)" % ", ".join(paths),
                "Applies only here. Regenerated from .projectdna/state.json; edit by telling Claude, not this file.",
                ""] + [render_rule(r) for r in rs]
        files[name] = "\n".join(fm + body) + "\n"
    return files


def managed_files(root):
    out = [os.path.join(root, "CLAUDE.md")]
    d = os.path.join(root, RULES_DIR)
    if os.path.isdir(d):
        out += [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.startswith(RULE_PREFIX) and n.endswith(".md")]
    return [p for p in out if os.path.exists(p)]


def managed_part(text, path):
    """The part of a file that this plugin owns."""
    if os.path.basename(path) == "CLAUDE.md":
        s, e = text.find(START), text.find(END)
        return text[s:e + len(END)] if s != -1 and e > s else ""
    return text if RULE_MARK in text else ""


def _write(path, text):
    tmp = path + ".pdna.tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def write_all(root, state):
    """Regenerate CLAUDE.md block and scoped rule files from state. Returns list of changed paths."""
    changed = []
    cm = os.path.join(root, "CLAUDE.md")
    old = ""
    if os.path.exists(cm):
        with open(cm) as f:
            old = f.read()
    new = splice_block(old, render_block(state))
    if new != old and (new or os.path.exists(cm)):
        _write(cm, new)
        changed.append(cm)

    want = render_rule_files(state)
    d = os.path.join(root, RULES_DIR)
    if want and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    if os.path.isdir(d):
        for n in os.listdir(d):
            fp = os.path.join(d, n)
            if n.startswith(RULE_PREFIX) and n.endswith(".md") and n not in want:
                with open(fp) as f:
                    if RULE_MARK in f.read():  # only delete files we wrote
                        os.remove(fp)
                        changed.append(fp)
    for n, text in want.items():
        fp = os.path.join(d, n)
        cur = None
        if os.path.exists(fp):
            with open(fp) as f:
                cur = f.read()
        if cur != text:
            _write(fp, text)
            changed.append(fp)
    return changed
