#!/usr/bin/env python3
"""Read-only views of the project memory, for the /projectdna:history and /projectdna:health commands.

    cli.py history <rule id, id prefix, or words from the rule>
    cli.py health

Reads .projectdna/events.jsonl and state.json; never writes anything (it does not even create .projectdna/).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from projectdna import conditions  # noqa: E402
from projectdna.sanitize import redact  # noqa: E402

KIND = {"explicit_user": "said by the developer", "accepted_proposal": "accepted proposal",
        "verified_outcome": "observed: failed, then this worked", "inferred": "inferred",
        "existing_instruction": "written in a project file"}


def load(root):
    d = os.path.join(root, ".projectdna")
    state, events = {"rules": {}}, []
    try:
        with open(os.path.join(d, "state.json")) as f:
            state = json.load(f)
    except (OSError, ValueError):
        pass
    try:
        with open(os.path.join(d, "events.jsonl")) as f:
            for line in f:
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return state, events


def find(state, query):
    q = " ".join(query.split()).lower()
    rs = state.get("rules", {})
    if not q:
        return []
    if q in rs:
        return [rs[q]]
    by_prefix = [r for rid, r in rs.items() if rid.startswith(q)]
    if by_prefix:
        return by_prefix
    words = q.split()
    return [r for r in rs.values() if all(w in r["instruction"].lower() for w in words)]


def describe_event(ev, rid):
    t, d = ev.get("type"), ev.get("data") or {}
    when = (ev.get("at") or "")[:16].replace("T", " ")
    if t in ("rule_added", "resolution_verified") and (d.get("rule") or {}).get("id") == rid:
        r = d["rule"]
        src = r.get("source", {})
        s = "created (%s%s)" % (KIND.get(src.get("kind"), src.get("kind")),
                                ", by %s" % src["author"] if src.get("author") else "")
        if src.get("origin"):
            s += " from %s" % src["origin"]
        if t == "resolution_verified":
            s += "; failed command: `%s`" % d.get("signature", "")
    elif t == "rule_added":
        s = "rule %s created, which replaces this one" % (d.get("rule") or {}).get("id")
    elif t == "rule_superseded":
        s = "superseded by %s" % d.get("new_id")
        if d.get("removed_line"):
            s += "; removed the line `%s` from %s" % (d["removed_line"], d.get("file", "its file"))
    elif t == "rule_retired":
        s = "retired: %s" % (d.get("reason") or "ended")
        if d.get("removed_line"):
            s += "; removed the line `%s` from %s" % (d["removed_line"], d.get("file", "its file"))
    elif t == "rule_repaired":
        s = "repaired: %s" % d.get("reason", "")
        p = d.get("patch") or {}
        if p.get("instruction"):
            s += "; now reads \"%s\"" % p["instruction"]
    elif t == "rule_marked_stale":
        s = "marked stale: %s" % d.get("reason", "")
    elif t == "rule_revalidated":
        s = "valid again"
    elif t == "rule_repeated":
        s = "repeated by the developer" + (" as a correction" if d.get("is_correction") else "")
    elif t == "violation_attempted":
        s = "broken (reminded): %s" % d.get("action", "")
    elif t == "guard_escalated":
        s = "guard now blocks: %s" % d.get("reason", "")
    elif t == "violation_blocked":
        s = "blocked: %s" % d.get("action", "")
    else:
        s = t
    return "  %s  %s" % (when, s)


def related(ev, rid):
    d = ev.get("data") or {}
    return ev.get("rule_id") == rid or d.get("new_id") == rid or (d.get("rule") or {}).get("id") == rid


def history(root, query):
    state, events = load(root)
    if not state.get("rules"):
        return "ProjectDNA has no rules for this project yet."
    found = find(state, query)
    if not found:
        return "No rule matches \"%s\". Try an id (r-…) or words from the rule; /projectdna:health lists them." % query
    out = []
    for r in found[:5]:
        out.append("%s [%s]  %s" % (r["id"], r["status"], r["instruction"]))
        if r.get("rationale"):
            out.append("  Why: %s" % r["rationale"])
        out.append("  Applies: %s" % (", ".join(r["scope"]["paths"]) or "whole repo"))
        exp = (r.get("expires_when") or {}).get("condition")
        if exp:
            out.append("  Ends when: %s" % conditions.describe(exp))
        if r.get("guard"):
            out.append("  Guard: %s, %s" % (r["guard"]["type"], r["guard"]["mode"]))
        st = r.get("stats", {})
        out.append("  Counters: reminded %d, blocked %d, corrections %d" % (
            st.get("attempts", 0), st.get("blocked", 0), st.get("corrections", 0)))
        out.append("  History (UTC):")
        out += [describe_event(e, r["id"]) for e in events if related(e, r["id"])]
        for h in r.get("history") or []:
            out.append("  (before %s: \"%s\")" % (h.get("event", "change"), (h.get("before") or {}).get("instruction", "")))
        out.append("")
    if len(found) > 5:
        out.append("…and %d more; be more specific." % (len(found) - 5))
    return "\n".join(out).rstrip()


def health(root):
    state, events = load(root)
    rs = list(state.get("rules", {}).values())
    if not rs:
        return "ProjectDNA has no rules for this project yet."
    learned = [r for r in rs if r["source"]["kind"] != "existing_instruction"]
    imported = [r for r in rs if r["source"]["kind"] == "existing_instruction" and r["status"] in ("active", "stale")]
    by = {}
    for r in learned:
        by[r["status"]] = by.get(r["status"], 0) + 1
    out = ["ProjectDNA health (%d events, last change %s)" % (len(events), (state.get("updated_at") or "")[:16]),
           "Learned rules: " + ", ".join("%d %s" % (by[k], k) for k in ("active", "stale", "superseded", "retired")
                                         if by.get(k)),
           "Imported from your files (not copied): %d lines" % len(imported)]
    active = [r for r in learned if r["status"] == "active"]
    guards = [r for r in active if r.get("guard")]
    out.append("Guards: %d enforcing, %d advisory" % (sum(1 for r in guards if r["guard"]["mode"] == "enforce"),
                                                    sum(1 for r in guards if r["guard"]["mode"] == "advisory")))
    tot = lambda k: sum(r.get("stats", {}).get(k, 0) for r in learned)
    out.append("Totals: %d reminders, %d blocks, %d corrections" % (tot("attempts"), tot("blocked"), tot("corrections")))
    stale = [r for r in learned if r["status"] == "stale"]
    if stale:
        out.append("Stale (check with the developer):")
        out += ["  %s  %s (%s)" % (r["id"], r["instruction"], r.get("stale_reason")) for r in stale]
    conflicts = [r for r in active if r.get("conflicts_with")]
    if conflicts:
        out.append("Conflicts with a written line (update the file):")
        out += ["  %s  %s" % (r["id"], r["instruction"]) for r in conflicts]
    unverified = [r for r in active if r["source"]["kind"] == "inferred"]
    if unverified:
        out.append("Inferred, never confirmed by the developer:")
        out += ["  %s  %s" % (r["id"], r["instruction"]) for r in unverified]
    ending = [r for r in active if r.get("expires_when")]
    if ending:
        out.append("Rules with an end condition:")
        out += ["  %s  %s (ends when %s)" % (r["id"], r["instruction"],
                                             conditions.describe(r["expires_when"]["condition"])) for r in ending]
    d = os.path.join(root, ".projectdna")
    try:
        with open(os.path.join(d, "queue.jsonl")) as f:
            q = sum(1 for line in f if line.strip())
    except OSError:
        q = 0
    if q:
        out.append("Waiting for extraction (model was unavailable): %d prompt(s); processed at next session start" % q)
    if os.path.exists(os.path.join(d, "errors.log")):
        out.append("Internal errors were logged: .projectdna/errors.log")
    out.append("Active rules:")
    out += ["  %s  %s%s" % (r["id"], r["instruction"], "  [blocks]" if r.get("guard") and r["guard"]["mode"] == "enforce"
                            else "") for r in active]
    return "\n".join(out)


def main():
    root = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "history":
        text = history(root, " ".join(sys.argv[2:]))
    elif cmd == "health":
        text = health(root)
    else:
        text = __doc__
    print(redact(text))


if __name__ == "__main__":
    main()
