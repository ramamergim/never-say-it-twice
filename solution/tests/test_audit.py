"""Regression tests for the final audit: scoped command guards, guards on written instructions, expiry checks,
scope-aware projection and wider secret loading."""
import json, os, subprocess, sys, unittest
from _helpers import TempProject
from projectdna import existing, project, rules, sanitize
from projectdna.store import Store

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "main.py")


_FAKE = None


def _fake_claude_dir():
    """A `claude` that fails at once: no real model call from these tests (extraction is then queued)."""
    global _FAKE
    if _FAKE is None:
        import tempfile
        _FAKE = tempfile.mkdtemp(prefix="pdna-fake-")
        with open(os.path.join(_FAKE, "claude"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(_FAKE, "claude"), 0o755)
    return _FAKE


def hook(root, event, payload):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=root, PATH=_fake_claude_dir() + os.pathsep + os.environ["PATH"])
    env.pop("PROJECTDNA_CHILD", None)
    p = subprocess.run([sys.executable, HOOK, event], input=json.dumps(payload), capture_output=True, text=True,
                       env=env, timeout=20)
    return json.loads(p.stdout) if p.stdout.strip() else {}


def bash(root, cmd, cwd=None, sid="s1"):
    out = hook(root, "PreToolUse", {"session_id": sid, "tool_name": "Bash", "tool_input": {"command": cmd},
                                    "cwd": cwd or root})
    return out.get("hookSpecificOutput", {})


def denied(o):
    return o.get("permissionDecision") == "deny"


def add_rule(st, **d):
    r = rules.make_rule(d, author="Ana")
    st.commit([{"type": "rule_added", "rule_id": r["id"], "session": "s0", "data": {"rule": r}}])
    return r["id"]


NPM = {"type": "command", "config": {"executable": "npm", "subcommands": [], "flags": []}, "mode": "advisory"}


def git(root, *a):
    subprocess.run(["git", "-C", root] + list(a), capture_output=True, check=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid"))


class TestScopedCommandGuard(unittest.TestCase):
    """P0-1: a command guard of a scoped rule must not fire outside its scope (monorepo)."""

    def setUp(self):
        self.tp = TempProject()
        self.root = self.tp.__enter__()
        for d in ("frontend", "backend"):
            os.makedirs(os.path.join(self.root, d))
        st = Store(self.root)
        self.rid = add_rule(st, instruction="Use pnpm in frontend, never npm.", rationale="the lockfile is pnpm's",
                            scope_paths=["frontend/**"], guard=NPM)

    def tearDown(self):
        self.tp.__exit__()

    def test_backend_npm_is_never_touched(self):
        be = os.path.join(self.root, "backend")
        for _ in range(3):
            o = bash(self.root, "npm install", cwd=be)
            self.assertFalse(denied(o))
            self.assertNotIn("ProjectDNA reminder", o.get("additionalContext") or "")
        self.assertEqual(Store(self.root).load_state()["rules"][self.rid]["stats"]["attempts"], 0)
        self.assertFalse(denied(bash(self.root, "cd backend && npm test")))
        self.assertFalse(denied(bash(self.root, "npm --prefix backend install")))
        self.assertFalse(denied(bash(self.root, "npm install")))  # project root: outside the frontend scope

    def test_frontend_npm_reminds_then_blocks(self):
        fe = os.path.join(self.root, "frontend")
        o = bash(self.root, "npm install", cwd=fe)
        self.assertFalse(denied(o))
        self.assertIn("ProjectDNA reminder", o.get("additionalContext") or "")
        self.assertTrue(denied(bash(self.root, "cd frontend && npm install left-pad")))
        self.assertTrue(denied(bash(self.root, "npm --prefix frontend ci")))
        # escalation does not leak into the backend
        self.assertFalse(denied(bash(self.root, "npm install", cwd=os.path.join(self.root, "backend"))))

    def test_cd_out_of_scope_is_judged_where_npm_runs(self):
        fe = os.path.join(self.root, "frontend")
        for _ in range(3):
            self.assertFalse(denied(bash(self.root, "cd ../backend && npm i", cwd=fe)))
            self.assertFalse(denied(bash(self.root, "cd frontend && ls; cd ../backend && npm test")))
        self.assertEqual(Store(self.root).load_state()["rules"][self.rid]["stats"]["attempts"], 0)
        bash(self.root, "cd backend; cd ../frontend && npm i")
        self.assertTrue(denied(bash(self.root, "npm ci frontend/", cwd=self.root)))

    def test_scoped_rule_reaches_claude_for_bare_folder_names(self):
        o = hook(self.root, "UserPromptSubmit", {"session_id": "p1", "prompt": "Release the frontend."})
        # (no model in tests: extraction is queued; the scoped rule is still injected for the named folder)
        self.assertIn("pnpm", json.dumps(o))
        o = bash(self.root, "cd frontend && cat Makefile", sid="p2")
        self.assertIn("pnpm", o.get("additionalContext") or "")
        o = bash(self.root, "cat Makefile", cwd=os.path.join(self.root, "backend"), sid="p3")
        self.assertNotIn("pnpm", o.get("additionalContext") or "")

    def test_unscoped_rule_still_applies_everywhere(self):
        st = Store(self.root)
        add_rule(st, instruction="Never run make deploy.", rationale="release writes the changelog",
                 guard={"type": "command", "mode": "enforce",
                        "config": {"executable": "make", "subcommands": ["deploy"], "flags": []}})
        self.assertTrue(denied(bash(self.root, "make deploy", cwd=os.path.join(self.root, "backend"))))
        self.assertTrue(denied(bash(self.root, "make deploy")))


class TestScopedGuardSelfTest(unittest.TestCase):
    """Found by the live scope_isolation run: the self-test ignored scope, so a correct allow example outside the
    scope (`cd backend && make deploy`) made the guard fail and it was dropped."""

    def test_scoped_guard_installed(self):
        from projectdna import learn
        with TempProject() as root:
            st = Store(root)
            cand = {"op": "add", "instruction": "Never run make deploy in frontend/; use make publish.",
                    "rationale": "publish uploads the assets to the CDN", "author_kind": "explicit_user",
                    "scope": {"paths": ["frontend/**"]}, "scope_paths": ["frontend/**"],
                    "guard": {"type": "command", "executable": "make", "subcommands": ["deploy"],
                              "should_block": ["cd frontend && make deploy"],
                              "should_allow": ["cd backend && make deploy", "make publish"]},
                    "enforce_immediately": True}
            notes = learn.apply(st, st.load_state(), {"candidates": [cand]}, session="s", author="Ana")
            r = list(st.load_state()["rules"].values())[0]
            self.assertEqual(r["scope"]["paths"], ["frontend/**"], notes)
            self.assertIsNotNone(r["guard"], notes)
            self.assertEqual(r["guard"]["mode"], "enforce")
            # unscoped, the same allow example is a real contradiction and still fails
            from projectdna import guards
            self.assertTrue(guards.self_test(r["guard"]))


class TestWrittenInstructionGuards(unittest.TestCase):
    """P0-2: a restriction already written in CLAUDE.md is guarded: reminder first, then blocked."""

    def test_derive(self):
        cases = {
            "Use pnpm, not npm.": ("command", "npm"),
            "Deploy with `make release`, not `make deploy`.": ("command", "make"),
            "Never use `git push --force`.": ("command", "git"),
            "Run tests with ./scripts/test.sh, not pytest.": ("command", "pytest"),
            "Do not change anything in src/legacy/.": ("path_protect", None),
        }
        for text, (typ, exe) in cases.items():
            g = existing.derive_guard(text)
            self.assertIsNotNone(g, text)
            self.assertEqual(g["type"], typ, text)
            self.assertEqual(g["mode"], "advisory", text)
            if exe:
                self.assertEqual(g["config"]["executable"], exe, text)
        for text in ("Do not edit src/legacy/ until v3 ships.", "The app is not finished yet.",
                     "Use the staging DB, not production data.", "Only run npm when the lockfile changes."):
            self.assertIsNone(existing.derive_guard(text), text)

    def test_repeated_violation_escalates_without_restating(self):
        with TempProject() as root:
            with open(os.path.join(root, "CLAUDE.md"), "w") as f:
                f.write("# Project\n\n- Use pnpm, not npm.\n")
            hook(root, "SessionStart", {"session_id": "s1"})
            st = Store(root)
            r = [x for x in st.load_state()["rules"].values() if x["source"]["kind"] == "existing_instruction"][0]
            self.assertEqual(r["guard"]["config"]["executable"], "npm")
            o = bash(root, "npm install", sid="s1")
            self.assertFalse(denied(o))
            self.assertIn("ProjectDNA reminder", o.get("additionalContext") or "")
            hook(root, "SessionStart", {"session_id": "s2"})  # a later session, nobody restated it
            o = bash(root, "npm install", sid="s2")
            self.assertTrue(denied(o))
            self.assertIn("written in the project's instructions", o["permissionDecisionReason"])
            self.assertFalse(denied(bash(root, "pnpm install", sid="s2")))
            with open(os.path.join(root, "CLAUDE.md")) as f:
                self.assertIn("- Use pnpm, not npm.", f.read())  # the developer's file is untouched

    def test_scoped_written_rule_guard_respects_scope(self):
        with TempProject() as root:
            os.makedirs(os.path.join(root, ".claude", "rules"))
            os.makedirs(os.path.join(root, "backend"))
            with open(os.path.join(root, ".claude", "rules", "frontend.md"), "w") as f:
                f.write('---\npaths:\n  - "frontend/**"\n---\n- Use pnpm, not npm.\n')
            hook(root, "SessionStart", {"session_id": "s1"})
            for _ in range(3):
                self.assertFalse(denied(bash(root, "npm install", cwd=os.path.join(root, "backend"))))
            bash(root, "cd frontend && npm i")
            self.assertTrue(denied(bash(root, "cd frontend && npm i")))


class TestExpiry(unittest.TestCase):
    """P1-4: expiry is re-checked every time, and only a real retirement counts as an expiry."""

    def test_tag_created_mid_session_stops_blocking(self):
        with TempProject() as root:
            git(root, "init", "-q")
            git(root, "commit", "-q", "--allow-empty", "-m", "init")
            st = Store(root)
            rid = add_rule(st, instruction="Never run make deploy until v3.0 is tagged.", rationale="freeze",
                           expires_when={"type": "git_tag_exists", "pattern": "v3.0"},
                           guard={"type": "command", "mode": "enforce",
                                  "config": {"executable": "make", "subcommands": ["deploy"], "flags": []}})
            self.assertEqual(st.load_state()["rules"][rid]["status"], "active")
            self.assertTrue(denied(bash(root, "make deploy")))
            self.assertTrue(denied(bash(root, "make deploy")))  # same session, checked again
            git(root, "tag", "v3.0")
            o = bash(root, "make deploy")
            self.assertFalse(denied(o))
            self.assertIn("just ended", o.get("additionalContext") or "")
            self.assertEqual(Store(root).load_state()["rules"][rid]["status"], "retired")

    def test_stale_note_is_not_an_expiry(self):
        with TempProject() as root:
            git(root, "init", "-q")
            git(root, "commit", "-q", "--allow-empty", "-m", "init")
            open(os.path.join(root, "deploy.sh"), "w").close()
            st = Store(root)
            rid = add_rule(st, instruction="Never run make deploy until v9 is tagged; use deploy.sh.",
                           rationale="freeze", evidence=[{"type": "file_exists", "path": "deploy.sh"}],
                           expires_when={"type": "git_tag_exists", "pattern": "v9"},
                           guard={"type": "command", "mode": "enforce",
                                  "config": {"executable": "make", "subcommands": ["deploy"], "flags": []}})
            os.remove(os.path.join(root, "deploy.sh"))  # evidence fails: revalidation returns a stale note
            o = bash(root, "make deploy")
            self.assertNotIn("just ended", json.dumps(o))
            self.assertNotEqual(Store(root).load_state()["rules"][rid]["status"], "retired")


class TestProjectionScopes(unittest.TestCase):
    """P1-6: identical text under different scopes is kept once per scope."""

    def test_same_text_two_scopes(self):
        with TempProject() as root:
            st = Store(root)
            a = add_rule(st, instruction="Run the linter before committing.", rationale="CI fails otherwise",
                         scope_paths=["frontend/**"])
            b = add_rule(st, instruction="Run the linter before committing.", rationale="CI fails otherwise",
                         scope_paths=["backend/**"])
            c = add_rule(st, instruction="Run the linter before committing.", rationale="CI fails otherwise",
                         scope_paths=["backend/**"])
            files = project.render_rule_files(st.load_state())
            text = "\n".join(files.values())
            self.assertIn(a, text)
            self.assertEqual((b in text) + (c in text), 1)  # a true duplicate (same text, same scope): one kept
            self.assertEqual(len(files), 2)


class TestSecretLoading(unittest.TestCase):
    """P1-5: nested .env files, short passwords, multi-line values and unexpected names."""

    def setUp(self):
        sanitize._KNOWN.clear()

    def tearDown(self):
        sanitize._KNOWN.clear()

    def test_env_variants(self):
        with TempProject() as root:
            os.makedirs(os.path.join(root, "services", "api"))
            os.makedirs(os.path.join(root, "node_modules", "x"))
            with open(os.path.join(root, "services", "api", ".env.local"), "w") as f:
                f.write("DB_PASS=pa55\n"
                        "STRIPE_LIVE=Zq8!vR2#kT\n"
                        "GCP_JSON='{\n  \"type\": \"service_account\",\n  \"client_id\": \"98d7f6e5c4b3a2\"\n}'\n"
                        "NODE_ENV=production\nPORT=3000\nAPI_URL=https://api.example.com/v1\n")
            with open(os.path.join(root, "node_modules", "x", ".env"), "w") as f:
                f.write("VENDOR_TOKEN=vendor-secret-123\n")
            with open(os.path.join(root, ".env.example"), "w") as f:
                f.write("DB_PASS=example-pass-1\n")
            sanitize.load_known(root, environ={})
            text = ("login with pa55 then Zq8!vR2#kT and \"client_id\": \"98d7f6e5c4b3a2\" in production "
                    "on port 3000 via https://api.example.com/v1; the word pa55word and compass stay")
            out = sanitize.redact(text)
            for leaked in ("pa55 ", "Zq8!vR2#kT", "98d7f6e5c4b3a2"):
                self.assertNotIn(leaked, out)
            for kept in ("production", "3000", "https://api.example.com/v1", "pa55word", "compass"):
                self.assertIn(kept, out)
            self.assertNotIn("vendor-secret-123", sanitize._KNOWN)
            self.assertNotIn("example-pass-1", sanitize._KNOWN)


if __name__ == "__main__":
    unittest.main()
