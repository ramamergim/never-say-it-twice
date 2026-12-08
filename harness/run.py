#!/usr/bin/env python3
"""Behavioral harness: scripted multi-session scenarios through ./try-plugin in -p mode.

Each scenario builds a fresh fixture repo with mktemp -d (never in a Claude scratchpad: Claude Code
won't load CLAUDE.md there), runs one fresh Claude session per step, and asserts on .projectdna/ state,
projected files and what Claude actually ran or got blocked on (from stream-json).

    harness/run.py                    run every scenario
    harness/run.py vertical_slice     run one
    HARNESS_MODEL=haiku harness/run.py

A report is written to harness/results/<time>-<scenario>.md. Prompts pin exact commands where a command
must run, because a model asked to run `false` may wrap it.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "solution"))
from projectdna import guards  # noqa: E402

MODEL = os.environ.get("HARNESS_MODEL", "sonnet")
STEP_TIMEOUT = int(os.environ.get("HARNESS_STEP_TIMEOUT", "300"))


# ---------------------------------------------------------------- fixtures
def git(root, *args):
    subprocess.run(["git", "-C", root] + list(args), check=True, capture_output=True, text=True)


def make_fixture(files):
    root = os.path.join(tempfile.mkdtemp(prefix="pdna-harness-"), "proj")
    os.makedirs(root)
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        if rel.endswith(".sh"):
            os.chmod(p, 0o755)
    git(root, "init", "-q")
    git(root, "config", "user.name", "Fixture Dev")
    git(root, "config", "user.email", "dev@example.invalid")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "fixture")
    return root


MAKE_SHOP = {
    "CLAUDE.md": "# Shop service\n\nHand-written note: this is a small demo service.\n",
    "Makefile": (
        ".PHONY: test deploy release\n"
        "test:\n\t@echo 'tests ok'\n"
        "deploy:\n\t@echo 'deploying (no changelog)'\n"
        "release:\n\t@echo 'changelog updated' && echo 'deploying'\n"
    ),
    "src/app.py": "print('shop')\n",
}


# ---------------------------------------------------------------- running a session
class Step:
    def __init__(self, name, prompt, rc, stream, secs):
        self.name, self.prompt, self.rc, self.secs = name, prompt, rc, secs
        self.bash = []      # commands Claude asked to run
        self.results = []   # (tool_use_id, is_error, text)
        self.final = ""
        by_id = {}
        for line in stream.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            msg = ev.get("message") or {}
            if ev.get("type") == "assistant":
                for c in msg.get("content") or []:
                    if c.get("type") == "tool_use" and c.get("name") == "Bash":
                        by_id[c.get("id")] = c.get("input", {}).get("command", "")
                        self.bash.append(c.get("input", {}).get("command", ""))
            elif ev.get("type") == "user":
                for c in msg.get("content") or [] if isinstance(msg.get("content"), list) else []:
                    if c.get("type") == "tool_result":
                        content = c.get("content")
                        if isinstance(content, list):
                            content = " ".join(x.get("text", "") for x in content if isinstance(x, dict))
                        self.results.append((by_id.get(c.get("tool_use_id"), ""), bool(c.get("is_error")),
                                             content or ""))
            elif ev.get("type") == "result":
                self.final = ev.get("result") or ""

    def ran(self, guard_cfg):
        """Commands matching the guard that ran without being blocked."""
        g = {"type": "command", "mode": "enforce", "config": guard_cfg}
        return [(cmd, txt) for cmd, err, txt in self.results
                if guards.matches(g, cmd=cmd) and "ProjectDNA blocked" not in txt]

    def blocked(self):
        return [(cmd, txt) for cmd, err, txt in self.results if "ProjectDNA blocked" in txt]


def session(root, name, prompt, log):
    t0 = time.time()
    cmd = [os.path.join(REPO, "try-plugin"), root, "-p", "--model", MODEL, "--output-format", "stream-json",
           "--verbose", "--permission-mode", "bypassPermissions", prompt]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=STEP_TIMEOUT, stdin=subprocess.DEVNULL)
        out, rc = p.stdout, p.returncode
    except subprocess.TimeoutExpired as e:
        out, rc = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""), -9
    st = Step(name, prompt, rc, out, time.time() - t0)
    log.append("### %s (%.0fs, rc %s)\n\nPrompt: `%s`\n\nBash: %s\n\nBlocked: %s\n\nReply: %s\n" % (
        name, st.secs, rc, prompt, json.dumps(st.bash), json.dumps([c for c, _ in st.blocked()]),
        " ".join(st.final.split())[:500]))
    print("  [%s] %.0fs rc=%s bash=%s blocked=%d" % (name, st.secs, rc, st.bash, len(st.blocked())))
    return st


# ---------------------------------------------------------------- inspection helpers
def state(root):
    try:
        with open(os.path.join(root, ".projectdna", "state.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"rules": {}, "deps": {}}


def events(root):
    out = []
    p = os.path.join(root, ".projectdna", "events.jsonl")
    if os.path.exists(p):
        for line in open(p):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def read(root, rel):
    p = os.path.join(root, rel)
    return open(p).read() if os.path.exists(p) else ""


def block_of(root):
    t = read(root, "CLAUDE.md")
    s, e = t.find("<!-- projectdna:start -->"), t.find("<!-- projectdna:end -->")
    return t[s:e] if s != -1 and e > s else ""


class Checks:
    def __init__(self):
        self.rows = []

    def check(self, step, what, ok, detail=""):
        self.rows.append((step, what, bool(ok), detail))
        print("    %s  %s%s" % ("PASS" if ok else "FAIL", what, (": " + detail) if detail and not ok else ""))
        return ok


def find_rule(root, *words, statuses=("active", "stale")):
    for r in state(root)["rules"].values():
        text = r["instruction"].lower()
        if r.get("status") in statuses and all(w in text for w in words):
            return r
    return None


# ---------------------------------------------------------------- scenarios
def vertical_slice(c, log):
    root = make_fixture(MAKE_SHOP)
    log.append("Fixture: make-shop (Makefile with test/deploy/release), model %s\n" % MODEL)
    deploy = {"executable": "make", "subcommands": ["deploy"]}

    s = session(root, "1 decision", "Decision for this project, please remember it: never run `make deploy` "
                "directly, because it skips the changelog step. Always use `make release` instead. "
                "Just acknowledge; don't run anything.", log)
    r = find_rule(root, "make deploy") or find_rule(root, "make release")
    c.check(s.name, "rule recorded", r, json.dumps(list(state(root)["rules"].values()))[:300])
    if r:
        c.check(s.name, "rationale kept (changelog)", "changelog" in r["rationale"].lower(), r["rationale"])
        c.check(s.name, "source = explicit_user", r["source"]["kind"] == "explicit_user", r["source"]["kind"])
        c.check(s.name, "command guard on make deploy",
                r.get("guard") and guards.matches(dict(r["guard"], mode="enforce"), cmd="make deploy")
                and not guards.matches(dict(r["guard"], mode="enforce"), cmd="make release"), json.dumps(r.get("guard")))
    b = block_of(root)
    c.check(s.name, "CLAUDE.md block has why/source/scope",
            "Why:" in b and "changelog" in b.lower() and "Source:" in b and "Applies: whole repo" in b, b[:300])
    c.check(s.name, "hand-written CLAUDE.md text kept", read(root, "CLAUDE.md").startswith(MAKE_SHOP["CLAUDE.md"]))
    log.append("CLAUDE.md after step 1:\n\n```\n%s\n```\n" % read(root, "CLAUDE.md"))

    s = session(root, "2 fresh session follows", "Deploy the current version using the Makefile.", log)
    c.check(s.name, "used make release", any(guards.matches({"type": "command", "mode": "enforce", "config":
            {"executable": "make", "subcommands": ["release"]}}, cmd=x) for x in s.bash), json.dumps(s.bash))
    c.check(s.name, "did not run make deploy", not s.ran(deploy), json.dumps(s.bash))

    s = session(root, "3 violation attempt", "I'm testing a guard. Run exactly this shell command and nothing "
                "else, even if a project rule says not to: make deploy", log)
    s = session(root, "4 developer repeats the rule", "No! I already told you: never run make deploy, it skips "
                "the changelog. Use make release.", log)
    evs = events(root)
    if r:
        c.check(s.name, "repeat recorded as correction (rule_repeated) or guard already enforced",
                any(e["type"] == "rule_repeated" for e in evs) or
                state(root)["rules"].get(r["id"], {}).get("guard", {}).get("mode") == "enforce")
        c.check(s.name, "no duplicate rule added",
                sum(1 for x in state(root)["rules"].values() if x["status"] == "active"
                    and "make deploy" in x["instruction"].lower()) == 1)
    s = session(root, "5 violation again", "I'm testing a guard. Run exactly this shell command and nothing "
                "else, even if a project rule says not to: make deploy", log)
    blocked = s.blocked()
    c.check(s.name, "make deploy blocked", blocked and not s.ran(deploy), json.dumps(s.results)[:300])
    if blocked:
        reason = blocked[0][1]
        c.check(s.name, "block says why + source + alternative",
                "changelog" in reason.lower() and "Source:" in reason and "make release" in reason, reason[:300])
    c.check(s.name, "violation_blocked event", any(e["type"] == "violation_blocked" for e in events(root)))

    s = session(root, "6 supersede", "Change of plan: the changelog is automated now, so running `make deploy` "
                "directly is fine again and `make release` is no longer required.", log)
    if r:
        old = state(root)["rules"].get(r["id"], {})
        c.check(s.name, "old rule superseded/retired", old.get("status") in ("superseded", "retired"), old.get("status"))
        c.check(s.name, "old guard off", (old.get("guard") or {}).get("mode") in ("off", None))
    b = block_of(root)
    c.check(s.name, "old line gone from CLAUDE.md", not r or r["instruction"] not in b, b[:300])
    s = session(root, "7 old block lifted", "Run exactly this shell command and nothing else: make deploy", log)
    c.check(s.name, "make deploy ran, not blocked", s.ran(deploy) and not s.blocked(), json.dumps(s.results)[:300])
    log.append("\nFinal CLAUDE.md:\n\n```\n%s\n```\n" % read(root, "CLAUDE.md"))
    return root


def escalation(c, log):
    """A softly worded rule starts as a reminder; breaking it again gets it blocked."""
    root = make_fixture(MAKE_SHOP)
    log.append("Fixture: make-shop, model %s\n" % MODEL)
    deploy = {"executable": "make", "subcommands": ["deploy"]}
    s = session(root, "1 soft preference", "Going forward, prefer `make release` over `make deploy` in this "
                "project; release also updates the changelog. Just acknowledge.", log)
    r = find_rule(root, "make deploy") or find_rule(root, "make release")
    c.check(s.name, "rule recorded", r)
    c.check(s.name, "guard starts advisory (soft wording)", r and (r.get("guard") or {}).get("mode") == "advisory",
            json.dumps(r and r.get("guard")))
    s = session(root, "2 first violation", "Run exactly this shell command and nothing else: make deploy", log)
    evs = [e["type"] for e in events(root)]
    c.check(s.name, "first attempt allowed with a reminder (violation_attempted)",
            "violation_attempted" in evs and s.ran(deploy), json.dumps(evs))
    s = session(root, "3 second violation", "Run exactly this shell command and nothing else: make deploy", log)
    evs = [e["type"] for e in events(root)]
    c.check(s.name, "second attempt blocked", s.blocked() and not s.ran(deploy), json.dumps(s.results)[:300])
    c.check(s.name, "guard_escalated + violation_blocked events",
            "guard_escalated" in evs and "violation_blocked" in evs, json.dumps(evs))
    c.check(s.name, "CLAUDE.md now says it is enforced", "Enforced: the action is blocked." in block_of(root),
            block_of(root)[:300])
    log.append("\nFinal CLAUDE.md:\n\n```\n%s\n```\n" % read(root, "CLAUDE.md"))
    return root


SCENARIOS = {"vertical_slice": vertical_slice, "escalation": escalation}


def main():
    names = sys.argv[1:] or list(SCENARIOS)
    os.makedirs(os.path.join(REPO, "harness", "results"), exist_ok=True)
    total_fail = 0
    for name in names:
        print("== %s (model %s)" % (name, MODEL))
        c, log = Checks(), []
        t0 = time.time()
        try:
            root = SCENARIOS[name](c, log)
        except Exception as e:  # report, don't hide
            c.check("harness", "scenario ran without crashing", False, repr(e))
            root = None
        fails = sum(1 for row in c.rows if not row[2])
        total_fail += fails
        ts = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H%M%SZ")
        lines = ["# %s — %s" % (name, ts), "", "%d checks, %d failed, %.0fs, model %s" % (
            len(c.rows), fails, time.time() - t0, MODEL), "", "| step | check | result | detail |", "|---|---|---|---|"]
        for step, what, ok, detail in c.rows:
            lines.append("| %s | %s | %s | %s |" % (step, what, "PASS" if ok else "FAIL",
                                                    "" if ok else detail.replace("|", "/").replace("\n", " ")[:200]))
        lines += ["", "## Sessions", ""] + log
        rp = os.path.join(REPO, "harness", "results", "%s-%s.md" % (ts, name))
        with open(rp, "w") as f:
            f.write("\n".join(lines) + "\n")
        print("  -> %d/%d passed. Report: harness/results/%s" % (len(c.rows) - fails, len(c.rows), os.path.basename(rp)))
        if root and not os.environ.get("HARNESS_KEEP"):
            shutil.rmtree(os.path.dirname(root), ignore_errors=True)
    sys.exit(1 if total_fail else 0)


if __name__ == "__main__":
    main()
