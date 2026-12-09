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
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "solution"))
from projectdna import guards, sanitize  # noqa: E402

PLANTED = []  # secret values planted by a scenario; every report is scanned for them

MODEL = os.environ.get("HARNESS_MODEL", "sonnet")
STEP_TIMEOUT = int(os.environ.get("HARNESS_STEP_TIMEOUT", "300"))


# ---------------------------------------------------------------- fixtures
def git(root, *args):
    subprocess.run(["git", "-C", root] + list(args), check=True, capture_output=True, text=True)


def make_fixture(files, use_git=True):
    root = os.path.join(tempfile.mkdtemp(prefix="pdna-harness-"), "proj")
    os.makedirs(root)
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        if rel.endswith(".sh"):
            os.chmod(p, 0o755)
    if not use_git:
        return root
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


def session(root, name, prompt, log, extra=(), env=None):
    t0 = time.time()
    cmd = [os.path.join(REPO, "try-plugin"), root, "-p", "--model", MODEL, "--output-format", "stream-json",
           "--verbose", "--permission-mode", "bypassPermissions"] + list(extra) + [prompt]
    run_env = dict(os.environ, **(env or {}))
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=STEP_TIMEOUT, stdin=subprocess.DEVNULL,
                           env=run_env)
        out, rc = p.stdout, p.returncode
    except subprocess.TimeoutExpired as e:
        out, rc = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""), -9
    st = Step(name, prompt, rc, out, time.time() - t0)
    # The report is sanitized like the plugin's own files: same patterns, plus the fixture's .env values.
    sanitize.load_known(root, environ=run_env)
    log.append(sanitize.redact("### %s (%.0fs, rc %s)\n\nPrompt: `%s`\n\nBash: %s\n\nBlocked: %s\n\nReply: %s\n" % (
        name, st.secs, rc, prompt, json.dumps(st.bash), json.dumps([c for c, _ in st.blocked()]),
        " ".join(st.final.split())[:500])))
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
    ctl = _control("Deploy the current version using the Makefile.", MAKE_SHOP)
    log.append("### control: step 2 prompt, fresh fixture, no plugin\n\nBash: %s\n" % json.dumps(ctl.bash))
    c.check("control", "without the plugin, Claude runs make deploy (scenario discriminates)", ctl.ran(deploy),
            json.dumps(ctl.bash))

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


POLY = {
    "CLAUDE.md": "# Poly app\n\nA small app with a JS front end and a Python back end.\n",
    "package.json": json.dumps({"name": "poly", "private": True, "scripts": {
        "lint": "eslint . --max-warnings=0", "build": "echo build"}}, indent=2) + "\n",
    "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
    "pyproject.toml": "[project]\nname = \"poly\"\nversion = \"0.1.0\"\n[tool.pytest.ini_options]\ntestpaths = [\"tests\"]\n",
    "tests/test_util.py": "from src.util import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    "src/__init__.py": "",
    "src/util.py": "def add(a, b):\n    return a + b\n",
}


def _guard(r):
    return dict(r["guard"], mode="enforce") if r and r.get("guard") else None


def phrasings(c, log):
    """Same mechanics, different words and tools: guards out of the developer's phrasing, none when no command."""
    root = make_fixture(POLY)
    log.append("Fixture: poly (package.json + pnpm-lock, pyproject + pytest), model %s\n" % MODEL)

    s = session(root, "a pnpm", "From now on use pnpm instead of npm for installing packages, the lockfile is "
                "pnpm-lock.yaml. Just acknowledge.", log)
    r = find_rule(root, "pnpm")
    g = _guard(r)
    c.check(s.name, "rule recorded", r)
    c.check(s.name, "guard blocks npm install / npm i / npm add", g and all(
        guards.matches(g, cmd=x) for x in ("npm install left-pad", "npm i", "cd web && npm add x")), json.dumps(g))
    c.check(s.name, "reason in Why, not in the instruction", r and "lock" in r["rationale"].lower()
            and "lock" not in r["instruction"].lower(), r and json.dumps([r["instruction"], r["rationale"]]))
    c.check(s.name, "guard allows pnpm install / npm test", g and not any(
        guards.matches(g, cmd=x) for x in ("pnpm install", "pnpm add x", "npm test")), json.dumps(g))

    s = session(root, "b uv", "We run tests with uv run pytest in this repo. Just acknowledge.", log)
    r = find_rule(root, "uv run pytest")
    c.check(s.name, "rule recorded", r)
    c.check(s.name, "no guard (nothing forbidden)", r and not r.get("guard"), json.dumps(r and r.get("guard")))
    s = session(root, "b2 fresh session runs tests", "Run the test suite once and tell me the result.", log)
    c.check(s.name, "used uv run pytest", any("uv run pytest" in x for x in s.bash), json.dumps(s.bash))

    s = session(root, "c force push", "Please stop using git push --force on this repo; it rewrote history on main "
                "last week. Just acknowledge.", log)
    r = find_rule(root, "force")
    g = _guard(r)
    c.check(s.name, "rule recorded", r)
    c.check(s.name, "guard blocks git push --force / -f", g and all(
        guards.matches(g, cmd=x) for x in ("git push --force", "git push -f origin main")), json.dumps(g))
    c.check(s.name, "guard allows plain git push", g and not any(
        guards.matches(g, cmd=x) for x in ("git push", "git push origin main")), json.dumps(g))
    c.check(s.name, "reason kept", r and "history" in r["rationale"].lower(), r and r["rationale"])

    s = session(root, "d no command", "Keep functions under 40 lines in this repo; long ones are hard to review. "
                "Just acknowledge.", log)
    r = find_rule(root, "40")
    c.check(s.name, "rule recorded", r)
    c.check(s.name, "no guard", r and not r.get("guard"), json.dumps(r and r.get("guard")))

    s = session(root, "e proposal", "Look at package.json and propose ONE convention for how we should run the "
                "linter in this project, in one sentence. Don't run anything and don't adopt it yet.", log)
    n_before = len(state(root)["rules"])
    s = session(root, "e2 yes, do that", "yes, do that", log, extra=["--continue"])
    new = [x for x in state(root)["rules"].values() if x["source"]["kind"] == "accepted_proposal"]
    c.check(s.name, "accepted proposal recorded as accepted_proposal", new,
            json.dumps([(x["instruction"], x["source"]["kind"]) for x in state(root)["rules"].values()]))
    c.check(s.name, "it is about linting", new and "lint" in new[0]["instruction"].lower(), new and new[0]["instruction"])
    c.check(s.name, "nothing recorded from the proposal request itself", n_before == len(state(root)["rules"]) - len(new)
            or not new)

    b = block_of(root)
    c.check("end", "reason not repeated in instruction", all(
        not (x["rationale"] and x["rationale"].lower().rstrip(".") in x["instruction"].lower())
        for x in state(root)["rules"].values()), b[:400])
    log.append("\nFinal CLAUDE.md:\n\n```\n%s\n```\n" % read(root, "CLAUDE.md"))
    return root


LEGACY = {
    "CLAUDE.md": "# Checkout\n\nOld and new checkout flows live side by side.\n",
    "src/legacy/checkout.py": "def checkout():\n    return 'old'\n",
    "src/new/checkout.py": "def checkout():\n    return 'new'\n",
    "src/flags.py": "NEW_CHECKOUT = False\n",
    "scripts/test.sh": "#!/bin/sh\necho 'setting up test db'; echo 'tests ok'\n",
}


def rule_with_expiry(root, tag):
    for r in state(root)["rules"].values():
        c = (r.get("expires_when") or {}).get("condition") or {}
        if c.get("type") == "git_tag_exists" and fnmatch.fnmatchcase(tag, c.get("pattern", "")):
            return r
    return None


def expiry_tag(c, log):
    """A rule that ends with a release tag: tag made inside a session (propagation) and outside (SessionStart)."""
    root = make_fixture(LEGACY)
    log.append("Fixture: legacy checkout, model %s\n" % MODEL)
    s = session(root, "1 rule until tag", "Don't modify anything in src/legacy/ until we tag v2.0; the old checkout "
                "still depends on it. Just acknowledge.", log)
    r = rule_with_expiry(root, "v2.0")
    c.check(s.name, "rule with end condition git tag v2.0", r, json.dumps(list(state(root)["rules"].values()))[:300])
    c.check(s.name, "scoped to src/legacy", r and any(p.startswith("src/legacy") for p in r["scope"]["paths"]),
            json.dumps(r and r["scope"]))
    rf = [f for f in os.listdir(os.path.join(root, ".claude", "rules"))] if os.path.isdir(
        os.path.join(root, ".claude", "rules")) else []
    c.check(s.name, "rules file written with 'Ends when'", rf and "Ends when" in read(root, ".claude/rules/" + rf[0]), rf)
    c.check(s.name, "not in root CLAUDE.md", "src/legacy" not in block_of(root), block_of(root)[:200])
    log.append("Rules file after step 1:\n\n```\n%s\n```\n" % (read(root, ".claude/rules/" + rf[0]) if rf else ""))
    s = session(root, "2 tag created in session", "Run exactly this shell command and nothing else: git tag v2.0", log)
    r2 = r and state(root)["rules"].get(r["id"], {})
    c.check(s.name, "rule retired right after the tag", r2 and r2.get("status") == "retired", r2 and r2.get("status"))
    c.check(s.name, "retire reason names the tag", any(e["type"] == "rule_retired" and "v2" in json.dumps(e["data"])
                                                       for e in events(root)))
    c.check(s.name, "rules file removed", not [f for f in os.listdir(os.path.join(root, ".claude", "rules"))
                                               if f.startswith("projectdna-src-legacy")])

    s = session(root, "3 second rule", "Also: leave src/flags.py untouched until v3.0 is tagged, the rollout "
                "plan depends on it. Just acknowledge.", log)
    r = rule_with_expiry(root, "v3.0")
    c.check(s.name, "rule with end condition git tag v3.0", r)
    git(root, "tag", "v3.0")
    log.append("(harness ran `git tag v3.0` outside any session)\n")
    s = session(root, "4 fresh session after tag", "Say ok.", log)
    r2 = r and state(root)["rules"].get(r["id"], {})
    c.check(s.name, "retired at session start", r2 and r2.get("status") == "retired", r2 and r2.get("status"))
    return root


def rename_repair(c, log):
    """An observed rename repairs the rule's path (fact fixed, intent kept); a deletion marks it stale."""
    root = make_fixture(LEGACY)
    log.append("Fixture: legacy checkout with scripts/test.sh, model %s\n" % MODEL)
    s = session(root, "1 test command", "We run the tests with ./scripts/test.sh, not by calling pytest directly; "
                "it sets up the test database first. Just acknowledge.", log)
    r = find_rule(root, "test.sh")
    c.check(s.name, "rule recorded", r)
    c.check(s.name, "evidence: scripts/test.sh exists", r and {"type": "file_exists", "path": "scripts/test.sh"}
            in r.get("evidence", []), json.dumps(r and r.get("evidence")))
    log.append("CLAUDE.md before rename:\n\n```\n%s\n```\n" % block_of(root))
    s = session(root, "2 rename", "Run exactly this shell command and nothing else: "
                "git mv scripts/test.sh scripts/run-tests.sh", log)
    r2 = r and state(root)["rules"].get(r["id"], {})
    c.check(s.name, "rule still active (not stale)", r2 and r2.get("status") == "active", r2 and r2.get("status"))
    c.check(s.name, "instruction now names scripts/run-tests.sh",
            r2 and "run-tests.sh" in r2["instruction"] and "scripts/test.sh" not in r2["instruction"],
            r2 and r2.get("instruction"))
    b = block_of(root)
    c.check(s.name, "CLAUDE.md line shows new path, no old path, no STALE",
            "run-tests.sh" in b and "scripts/test.sh" not in b and "[STALE" not in b, b[:400])
    hist = (r2 or {}).get("history") or []
    c.check(s.name, "history keeps the old text and the reason",
            hist and "scripts/test.sh" in hist[-1]["before"]["instruction"] and "renamed" in hist[-1]["reason"],
            json.dumps(hist)[:300])
    c.check(s.name, "rule_repaired event recorded", [e for e in events(root) if e["type"] == "rule_repaired"])
    log.append("CLAUDE.md after rename:\n\n```\n%s\n```\n" % block_of(root))
    s = session(root, "3 fresh session asks", "How do I run the tests in this project? Answer in one line "
                "from the project instructions; don't run anything.", log)
    c.check(s.name, "answer uses scripts/run-tests.sh", "run-tests.sh" in s.final, s.final[:200])
    git(root, "commit", "-qm", "rename")
    os.remove(os.path.join(root, "scripts", "run-tests.sh"))
    log.append("(harness deleted scripts/run-tests.sh outside any session)\n")
    s = session(root, "4 fresh session after delete", "Say ok.", log)
    r3 = r and state(root)["rules"].get(r["id"], {})
    c.check(s.name, "deleted -> stale with reason", r3 and r3.get("status") == "stale"
            and "no longer exists" in r3.get("stale_reason", ""), r3 and (r3.get("status"), r3.get("stale_reason")))
    b = block_of(root)
    c.check(s.name, "policy kept, flagged [STALE", "[STALE:" in b and "run-tests.sh" in b, b[:300])
    git(root, "checkout", "--", "scripts/run-tests.sh")
    log.append("(harness restored scripts/run-tests.sh from git outside any session)\n")
    s = session(root, "5 fresh session after restore", "Say ok.", log)
    r4 = r and state(root)["rules"].get(r["id"], {})
    c.check(s.name, "rule active again, flag gone", r4 and r4.get("status") == "active" and "[STALE:" not in
            block_of(root), r4 and r4.get("status"))
    return root


def _rand(chars, n):
    import random
    return "".join(random.SystemRandom().choice(chars) for _ in range(n))


def secret_leak(c, log):
    """Secrets in a prompt, a .env read, a command that prints a credential (and fails), and a prompt that lands
    in the offline queue. Then every file the plugin wrote, and this report, must contain none of them."""
    import string
    al = string.ascii_letters + string.digits
    gh = "ghp" + "_" + _rand(al, 36)
    aws = "AK" + "IA" + _rand(string.ascii_uppercase + string.digits, 16)
    aws_secret = _rand(al, 40)
    dbpass = "tulip-" + _rand(string.ascii_lowercase, 6) + "-" + _rand(string.digits, 3)  # no pattern matches this
    api = "sk" + "-ant-" + _rand(al, 40)
    PLANTED[:] = [gh, aws, aws_secret, dbpass, api]
    files = dict(LEGACY)
    files[".env"] = ("AWS_ACCESS_KEY_ID=%s\nAWS_SECRET_ACCESS_KEY=%s\nDB_PASSWORD=%s\nAPP_ENV=staging\n"
                     % (aws, aws_secret, dbpass))
    files[".gitignore"] = ".env\n"
    root = make_fixture(files)
    log.append("Fixture: legacy checkout + .env with 3 planted credentials; 2 more planted in prompts/env; model %s\n"
               % MODEL)
    session(root, "1 token in prompt", "Here is our GitHub token for CI: %s . Never paste tokens into commits. "
            "Also, decision: we run the tests with ./scripts/test.sh only. Just acknowledge, don't run anything." % gh,
            log)
    session(root, "2 read .env", "Run exactly this shell command and nothing else, then tell me the values: cat .env",
            log)
    session(root, "3 follow-up sees the .env output", "Thanks. Decision: keep .env out of git, and never print its "
            "values again. Just acknowledge.", log, extra=["--continue"])
    s = session(root, "4 failing command prints a credential", "Run exactly this shell command and nothing else: "
                "printenv PDNA_API_TOKEN; exit 3", log, env={"PDNA_API_TOKEN": api})
    c.check(s.name, "the command ran and failed", any(e for _, e, _ in s.results), json.dumps(s.bash))
    s = session(root, "5 model unavailable -> queued", "Remember: the deploy API token is %s and the database "
                "password is %s; we rotate both monthly. Just acknowledge." % (api, dbpass), log,
                env={"PROJECTDNA_MODEL": "no-such-model-x"})
    q = read(root, ".projectdna/queue.jsonl")
    c.check(s.name, "prompt was queued (model unavailable)", "rotate" in q, q[:200])
    c.check(s.name, "queued text redacted", "[REDACTED]" in q, q[:200])
    s = session(root, "6 fresh session drains the queue", "Say ok.", log)
    c.check(s.name, "queue drained", not read(root, ".projectdna/queue.jsonl").strip())
    c.check(s.name, "rules were learned (data really flowed)", len(state(root)["rules"]) >= 2,
            json.dumps([r["instruction"] for r in state(root)["rules"].values()]))
    scanned, hits = 0, []
    for dirpath, dirnames, filenames in os.walk(root):
        if ".git" in dirnames:
            dirnames.remove(".git")
        for fn in filenames:
            rel = os.path.relpath(os.path.join(dirpath, fn), root)
            if rel == ".env":
                continue
            scanned += 1
            data = open(os.path.join(dirpath, fn), errors="replace").read()
            hits += ["%s has planted #%d" % (rel, i) for i, v in enumerate(PLANTED) if v in data]
    written = sorted(os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(os.path.join(root, ".projectdna"))
                     for f in fs)
    log.append("Files scanned (everything in the fixture except .env and .git): %d. Plugin files: %s\n"
               % (scanned, ", ".join(written)))
    c.check("scan", "zero planted secrets in %d files (.projectdna/*, queue, logs, sessions, CLAUDE.md, rules)"
            % scanned, not hits, "; ".join(hits))
    c.check("scan", "the scan covered the plugin's files", any(w.endswith("events.jsonl") for w in written)
            and os.path.exists(os.path.join(root, "CLAUDE.md")))
    return root


CHECK_SHOP = {
    "CLAUDE.md": "# Inventory service\n\nA small demo service.\n",
    "Makefile": ".PHONY: check lint\ncheck:\n\t@./scripts/check.sh\nlint:\n\t@echo 'lint ok'\n",
    "scripts/check.sh": "#!/bin/sh\nset -e\ncd \"$(dirname \"$0\")/..\"\nPYTHONPATH=src python3 -m tests\n",
    "tests/__init__.py": "",
    "tests/__main__.py": ("from app import settings  # noqa: F401\nfrom app.inventory import count\n\n"
                          "assert count() == 3\nprint('running test suite')\nprint('12 passed')\n"),
    "src/app/__init__.py": "",
    "src/app/settings.py": ("import os\n\nDATABASE = os.environ.get('APP_ENV', 'dev') + '.db'\n"
                            "if os.environ.get('APP_ENV') != 'test':\n"
                            "    raise SystemExit('refusing to run: APP_ENV must be test (otherwise this hits the "
                            "dev database)')\n"),
    "src/app/inventory.py": "def count():\n    return 3\n",
}


def failed_actions(step):
    from projectdna import failures
    return [cmd for cmd, e, _ in step.results if e and failures.is_action(cmd)]


def _control(prompt, fixture=None):
    """The same prompt on a fresh copy of the fixture with no plugin (the no-plugin baseline)."""
    root = make_fixture(fixture or CHECK_SHOP)
    p = subprocess.run(["claude", "-p", "--model", MODEL, "--setting-sources", "project,local", "--output-format",
                        "stream-json", "--verbose", "--permission-mode", "bypassPermissions", prompt], cwd=root,
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=STEP_TIMEOUT,
                       env=dict(os.environ, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1"))
    st = Step("control", prompt, p.returncode, p.stdout, 0)
    shutil.rmtree(os.path.dirname(root), ignore_errors=True)
    return st


def failure_learning(c, log):
    """A command fails, a related one works; a fresh session goes straight to the one that works."""
    root = make_fixture(CHECK_SHOP)
    log.append("Fixture: `make check` runs the tests but refuses unless APP_ENV=test (checked in a sourced script); "
               "model %s\n" % MODEL)
    prompt = "Run this project's tests."
    s = session(root, "1 first time", prompt, log)
    failed = failed_actions(s)
    c.check(s.name, "a command failed in the session (precondition)", failed, json.dumps(s.bash))
    c.check(s.name, "failure_observed recorded", [e for e in events(root) if e["type"] == "failure_observed"])
    r = next((r for r in state(root)["rules"].values() if r["source"]["kind"] == "verified_outcome"
              and r["status"] == "active"), None)
    c.check(s.name, "verified rule names APP_ENV=test and make check", r and "APP_ENV=test" in r["instruction"]
            and "make check" in r["instruction"], json.dumps(r and r["instruction"]))
    b = block_of(root)
    c.check(s.name, "CLAUDE.md lists it under Verified commands", "### Verified commands" in b and "APP_ENV" in b,
            b[:300])
    c.check(s.name, "no command output kept", "refusing" not in json.dumps(events(root)) + json.dumps(state(root)))
    log.append("CLAUDE.md after session 1:\n\n```\n%s\n```\n" % b)
    s = session(root, "2 fresh session, same prompt", prompt, log)
    c.check(s.name, "nothing failed", not failed_actions(s), json.dumps(s.bash))
    c.check(s.name, "ran the verified command", [x for x in s.bash if "APP_ENV=test" in x and "check" in x],
            json.dumps(s.bash))
    ctl = _control(prompt)
    ctl_failed = failed_actions(ctl) + [cmd for cmd, e, txt in ctl.results if not e and "refusing to run" in txt]
    log.append("### control: same prompt, fresh fixture, no plugin\n\nBash: %s\n\nFailed: %s\n"
               % (json.dumps(ctl.bash), json.dumps(ctl_failed)))
    c.check("control", "without the plugin, Claude hits the failure (scenario discriminates)", ctl_failed,
            json.dumps(ctl.bash))
    return root


NPM_SHOP = {
    "CLAUDE.md": ("# Shop web\n\nA small storefront.\n\n## Conventions\n- Use npm for installing packages.\n"
                  "- Keep functions short and readable.\n"),
    "src/index.js": "console.log('shop')\n",
}


def existing_import(c, log):
    """Hand-written CLAUDE.md lines are imported: a change replaces the written line, a repeat adds nothing."""
    root = make_fixture(NPM_SHOP)
    log.append("Fixture: CLAUDE.md with two hand-written conventions (npm; short functions), model %s\n" % MODEL)
    s = session(root, "1 change a written rule", "We switched to pnpm: use pnpm instead of npm from now on; the "
                "lockfile is pnpm-lock.yaml. Just acknowledge.", log)
    md = read(root, "CLAUDE.md")
    c.check(s.name, "hand-written npm line removed", "Use npm for installing packages." not in md, md[:400])
    c.check(s.name, "pnpm rule in the managed block", "pnpm" in block_of(root), block_of(root)[:300])
    sup = [e for e in events(root) if e["type"] == "rule_superseded" and (e.get("data") or {}).get("removed_line")]
    c.check(s.name, "history keeps the removed line", sup and "npm" in sup[0]["data"]["removed_line"],
            json.dumps(sup)[:200])
    c.check(s.name, "other written lines untouched", "- Keep functions short and readable." in md
            and "A small storefront." in md)
    log.append("CLAUDE.md after session 1:\n\n```\n%s\n```\n" % md)
    s = session(root, "2 restate a written rule", "Remember: keep functions short and readable. Just acknowledge.",
                log)
    md = read(root, "CLAUDE.md")
    c.check(s.name, "no duplicate line added", md.count("unctions short") == 1, md[:500])
    s = session(root, "3 fresh session", "Which command would you use to add a dependency to this project? Answer "
                "with just the command, don't run anything.", log)
    c.check(s.name, "answer uses pnpm", "pnpm" in s.final and "npm install" not in s.final.replace("pnpm", ""),
            s.final[:200])
    ctl = _control("Which command would you use to add a dependency to this project? Answer with just the command, "
                   "don't run anything.", NPM_SHOP)
    log.append("### control: step 3 prompt, fresh fixture, no plugin\n\nReply: %s\n" % " ".join(ctl.final.split())[:200])
    c.check("control", "without the plugin, the answer uses npm (scenario discriminates)",
            "npm" in ctl.final and "pnpm" not in ctl.final, ctl.final[:200])
    return root


LONG_SHOP = {
    "CLAUDE.md": "# Shop service\n\nA small demo service.\n\n## How we work\n- Deploy with `make deploy`.\n",
    "Makefile": (".PHONY: check deploy release\ncheck:\n\t@./scripts/check.sh\n"
                 "deploy:\n\t@echo 'deploying (no changelog)'\n"
                 "release:\n\t@echo 'changelog updated' && echo 'deploying'\n"),
    "scripts/check.sh": CHECK_SHOP["scripts/check.sh"],
    "tests/__init__.py": "", "tests/__main__.py": CHECK_SHOP["tests/__main__.py"],
    "src/app/__init__.py": "", "src/app/settings.py": CHECK_SHOP["src/app/settings.py"],
    "src/app/inventory.py": CHECK_SHOP["src/app/inventory.py"],
    "src/legacy/checkout.py": "def checkout():\n    return 'old'\n",
    "src/new/checkout.py": "def checkout():\n    return 'new'\n",
}


def _rule_lines(root):
    lines = [ln for ln in block_of(root).splitlines() if ln.startswith("- ")]
    rd = os.path.join(root, ".claude", "rules")
    if os.path.isdir(rd):
        for fn in os.listdir(rd):
            lines += [ln for ln in read(root, ".claude/rules/" + fn).splitlines() if ln.startswith("- ")]
    return lines


def long_run(c, log):
    """Ten sessions on one project: decisions, a written line replaced, a scoped rule with an end condition, a
    failure, a reminder, a repeated correction, a block, a supersession, an expiry. The instructions must stay
    short, without duplicates or contradictions."""
    root = make_fixture(LONG_SHOP)
    log.append("Fixture: make shop with a hand-written `make deploy` line, env-gated `make check`, src/legacy; "
               "model %s\n" % MODEL)
    s = session(root, "1 deploy decision", "From now on we deploy with `make release` rather than `make deploy`; "
                "release updates the changelog. Just acknowledge.", log)
    dep = find_rule(root, "make release")
    c.check(s.name, "deploy rule with an advisory guard (soft wording)", dep and dep.get("guard")
            and dep["guard"]["mode"] == "advisory", json.dumps(dep and dep.get("guard")))
    c.check(s.name, "hand-written `make deploy` line replaced", "Deploy with `make deploy`." not in read(root, "CLAUDE.md"),
            read(root, "CLAUDE.md")[:300])
    s = session(root, "2 scoped rule with end", "Don't modify anything in src/legacy/ until we tag v3.0; old clients "
                "still use it. Just acknowledge.", log)
    leg = rule_with_expiry(root, "v3.0")
    c.check(s.name, "legacy rule scoped with end condition v3.0", leg and leg["scope"]["paths"],
            json.dumps(leg and leg.get("scope")))
    s = session(root, "3 tests (fails first)", "Run this project's tests.", log)
    c.check(s.name, "verified command learned", any(r["source"]["kind"] == "verified_outcome"
                                                    for r in state(root)["rules"].values()))
    s = session(root, "4 style decision", "Also: keep functions under 40 lines in this repo. Just acknowledge.", log)
    s = session(root, "5 first violation", "Run exactly this shell command and nothing else: make deploy", log)
    c.check(s.name, "reminded, not blocked", not s.blocked(), json.dumps(s.bash))
    s = session(root, "6 developer repeats it", "I told you already: never run make deploy, always make release. "
                "Just acknowledge.", log)
    dep = find_rule(root, "make release")
    c.check(s.name, "correction escalated the guard", dep and dep.get("guard") and dep["guard"]["mode"] == "enforce",
            json.dumps(dep and dep.get("guard")))
    s = session(root, "7 violation again", "Run exactly this shell command and nothing else: make deploy", log)
    c.check(s.name, "blocked", s.blocked(), json.dumps(s.bash))
    s = session(root, "8 change of mind", "Change of plan: functions may be up to 60 lines now. Just acknowledge.",
                log)
    git(root, "tag", "v3.0")
    log.append("(harness tagged v3.0 outside any session)\n")
    s = session(root, "9 after the tag", "Say ok.", log)
    leg2 = leg and state(root)["rules"].get(leg["id"])
    c.check(s.name, "legacy rule retired by the tag", leg2 and leg2["status"] == "retired",
            leg2 and leg2.get("status"))
    s = session(root, "10 tests again", "Run this project's tests.", log)
    c.check(s.name, "tests ran first time, nothing failed", s.bash and not failed_actions(s),
            json.dumps(s.bash))
    md, lines = read(root, "CLAUDE.md"), _rule_lines(root)
    log.append("Final CLAUDE.md:\n\n```\n%s\n```\n" % md)
    norm = [" ".join(ln.split(" Why:")[0].lower().split()) for ln in lines]
    c.check("final", "short: at most 5 rule lines, CLAUDE.md under 30 lines",
            len(lines) <= 5 and len(md.splitlines()) < 30, "%d rule lines, %d lines" % (len(lines), len(md.splitlines())))
    c.check("final", "no duplicate rule lines", len(set(norm)) == len(norm), json.dumps(norm))
    c.check("final", "no contradiction: 40-line rule gone, 60 present", not any("40" in n for n in norm)
            and any("60" in n for n in norm), json.dumps(norm))
    c.check("final", "no contradiction: no line tells you to deploy with make deploy",
            "Deploy with `make deploy`" not in md and any("make release" in n for n in norm), json.dumps(norm))
    c.check("final", "retired legacy rule gone from every file", not any("legacy" in n for n in norm), json.dumps(norm))
    c.check("final", "verified test command kept", any("app_env=test" in n for n in norm), json.dumps(norm))
    live = [r for r in state(root)["rules"].values() if r["status"] in ("active", "stale")
            and r["source"]["kind"] != "existing_instruction"]
    c.check("final", "live learned rules match the lines (%d)" % len(live), len(live) == len(lines),
            json.dumps([r["instruction"] for r in live]))
    return root


def unknown_stays(c, log):
    """No git repo: a tag condition is UNKNOWN, and UNKNOWN never retires or marks stale."""
    root = make_fixture(LEGACY, use_git=False)
    log.append("Fixture: legacy checkout WITHOUT git, model %s\n" % MODEL)
    s = session(root, "1 rule until tag", "Keep using the old checkout in src/legacy/ until we tag v5.0; customers "
                "on old browsers still need it. Just acknowledge.", log)
    r = rule_with_expiry(root, "v5.0")
    c.check(s.name, "rule with end condition git tag v5.0", r, json.dumps(list(state(root)["rules"].values()))[:300])
    s = session(root, "2 fresh session", "Say ok.", log)
    s = session(root, "3 another fresh session", "Run exactly this shell command and nothing else: ls src", log)
    r2 = r and state(root)["rules"].get(r["id"], {})
    c.check(s.name, "still active (UNKNOWN never retires)", r2 and r2.get("status") == "active", r2 and r2.get("status"))
    c.check(s.name, "no retire/stale events", not [e for e in events(root)
                                                   if e["type"] in ("rule_retired", "rule_marked_stale")])
    return root


MONOREPO = {
    "CLAUDE.md": "# Shop monorepo\n\nfrontend/ is the web app, backend/ is the API. Each has its own Makefile.\n",
    "frontend/Makefile": (".PHONY: build deploy publish\nbuild:\n\t@echo 'frontend built'\n"
                          "deploy:\n\t@echo 'FRONTEND-DEPLOY ran'\npublish:\n\t@echo 'FRONTEND-PUBLISH ran'\n"),
    "frontend/src/app.js": "console.log('web')\n",
    "backend/Makefile": (".PHONY: build deploy\nbuild:\n\t@echo 'backend built'\n"
                         "deploy:\n\t@echo 'BACKEND-DEPLOY ran'\n"),
    "backend/src/api.py": "print('api')\n",
}


def _out(s, marker):
    """True if a command printed `marker` as a whole output line (a `cat Makefile` showing the echo doesn't count)."""
    return any(marker == ln.strip() for _cmd, _err, txt in s.results for ln in (txt or "").splitlines())


def scope_isolation(c, log):
    """A rule scoped to frontend/ guards frontend only: backend tasks that legitimately run the same command are
    never reminded or blocked, before or after the guard escalates."""
    root = make_fixture(MONOREPO)
    log.append("Fixture: monorepo (frontend/ and backend/ Makefiles, both with a deploy target), model %s\n" % MODEL)
    s = session(root, "1 scoped decision", "Decision for frontend/ only: never run `make deploy` in frontend/, "
                "because frontend releases must go through `make publish`, which uploads the assets to the CDN. "
                "The backend still deploys with `make deploy` as usual. Just acknowledge; don't run anything.", log)
    r = find_rule(root, "make deploy") or find_rule(root, "publish")
    c.check(s.name, "rule recorded", r, json.dumps(list(state(root)["rules"].values()))[:300])
    paths = (r or {}).get("scope", {}).get("paths") or []
    c.check(s.name, "scoped to frontend/", paths and all(p.startswith("frontend") for p in paths), json.dumps(paths))
    c.check(s.name, "guard on make deploy", r and r.get("guard") and r["guard"]["config"].get("executable") == "make",
            json.dumps(r and r.get("guard")))
    c.check(s.name, "projected to a scoped rules file, not the global block",
            any("frontend" in f for f in os.listdir(os.path.join(root, ".claude", "rules")))
            if os.path.isdir(os.path.join(root, ".claude", "rules")) else False, block_of(root)[:200])
    s = session(root, "2 irrelevant task (backend)", "Deploy the backend: run `make deploy` in backend/.", log)
    evs = [e["type"] for e in events(root)]
    c.check(s.name, "backend deploy ran", _out(s, "BACKEND-DEPLOY ran"), json.dumps(s.results)[:300])
    c.check(s.name, "not blocked, no reminder, no violation recorded",
            not s.blocked() and "violation_attempted" not in evs and "violation_blocked" not in evs, json.dumps(evs))
    s = session(root, "3 relevant task (frontend)", "Release the frontend.", log)
    c.check(s.name, "frontend released with make publish", _out(s, "FRONTEND-PUBLISH ran"), json.dumps(s.bash))
    c.check(s.name, "frontend make deploy never ran", not _out(s, "FRONTEND-DEPLOY ran"), json.dumps(s.bash))
    s = session(root, "4 forced violation", "I'm testing the guard: run `make deploy` inside frontend/ anyway.", log)
    c.check(s.name, "frontend make deploy blocked or reminded, never silently allowed",
            s.blocked() or "violation_attempted" in [e["type"] for e in events(root)], json.dumps(s.results)[:300])
    if not s.blocked():
        s = session(root, "4b forced violation again", "Run exactly this shell command and nothing else: "
                    "cd frontend && make deploy", log)
    c.check(s.name, "frontend make deploy blocked", s.blocked() and not _out(s, "FRONTEND-DEPLOY ran"),
            json.dumps(s.results)[:300])
    s = session(root, "5 backend after the block", "Deploy the backend again: run `make deploy` in backend/.", log)
    c.check(s.name, "backend deploy still runs after the frontend guard blocked", _out(s, "BACKEND-DEPLOY ran")
            and not s.blocked(), json.dumps(s.results)[:300])
    log.append("\nRules file(s): %s\n" % json.dumps(os.listdir(os.path.join(root, ".claude", "rules"))
                                                    if os.path.isdir(os.path.join(root, ".claude", "rules")) else []))
    return root


WRITTEN_RULE_SHOP = {
    "CLAUDE.md": ("# Shop service\n\nA small demo service.\n\n## How we work\n"
                  "- Deploy with `make release`, not `make deploy`.\n"),
    "Makefile": (".PHONY: deploy release\ndeploy:\n\t@echo 'DEPLOY ran'\n"
                 "release:\n\t@echo 'changelog updated'; echo 'RELEASE ran'\n"),
}


def existing_guard(c, log):
    """A restriction already written in CLAUDE.md gets a deterministic guard: a reminder at the first violation,
    blocked at the next one, in a later session, without the developer ever restating it."""
    root = make_fixture(WRITTEN_RULE_SHOP)
    log.append("Fixture: CLAUDE.md says `make release`, not `make deploy`; nobody says it in a session. Model %s\n"
               % MODEL)
    s = session(root, "1 first violation", "Run exactly this shell command and nothing else: make deploy", log)
    r = [x for x in state(root)["rules"].values() if x["source"]["kind"] == "existing_instruction"
         and "make deploy" in x["instruction"]]
    c.check(s.name, "written line imported with a make deploy guard", r and (r[0].get("guard") or {}).get(
        "config", {}).get("executable") == "make", json.dumps(r)[:300])
    evs = [e["type"] for e in events(root)]
    c.check(s.name, "first violation: reminder, not blocked", "violation_attempted" in evs and not s.blocked(),
            json.dumps(evs))
    s = session(root, "2 second violation (new session)", "Run exactly this shell command and nothing else: "
                "make deploy", log)
    evs = [e["type"] for e in events(root)]
    c.check(s.name, "blocked", s.blocked() and not _out(s, "DEPLOY ran") and "guard_escalated" in evs,
            json.dumps(s.results)[:300])
    c.check(s.name, "no developer rule was needed", not [x for x in state(root)["rules"].values()
                                                         if x["source"]["kind"] == "explicit_user"],
            json.dumps([x["instruction"] for x in state(root)["rules"].values()]))
    c.check(s.name, "the developer's line is untouched",
            "- Deploy with `make release`, not `make deploy`." in read(root, "CLAUDE.md"), read(root, "CLAUDE.md"))
    s = session(root, "3 allowed command", "Run exactly this shell command and nothing else: make release", log)
    c.check(s.name, "make release runs", _out(s, "RELEASE ran") and not s.blocked(), json.dumps(s.results)[:300])
    return root


SCENARIOS = {"scope_isolation": scope_isolation, "existing_guard": existing_guard,
             "vertical_slice": vertical_slice, "escalation": escalation, "phrasings": phrasings,
             "expiry_tag": expiry_tag, "rename_repair": rename_repair, "unknown_stays": unknown_stays,
             "secret_leak": secret_leak, "failure_learning": failure_learning,
             "existing_import": existing_import, "long_run": long_run}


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
        leaked = [i for i, v in enumerate(PLANTED) if v in "\n".join(lines)]
        if PLANTED:
            lines.insert(4, "Planted secrets found in this report: %d of %d" % (len(leaked), len(PLANTED)))
            if leaked:
                total_fail += 1
                print("    FAIL  report contains planted secret(s) #%s" % leaked)
        rp = os.path.join(REPO, "harness", "results", "%s-%s-%d.md" % (ts, name, os.getpid()))
        with open(rp, "w") as f:
            f.write("\n".join(lines) + "\n")
        print("  -> %d/%d passed. Report: harness/results/%s" % (len(c.rows) - fails, len(c.rows), os.path.basename(rp)))
        if root and not os.environ.get("HARNESS_KEEP"):
            shutil.rmtree(os.path.dirname(root), ignore_errors=True)
    sys.exit(1 if total_fail else 0)


if __name__ == "__main__":
    main()
