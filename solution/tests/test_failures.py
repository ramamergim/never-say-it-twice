import os, unittest
from _helpers import TempProject
from projectdna import failures
from projectdna.store import Store
from test_learn_hooks import hook


def fail(root, cmd, err="Exit code 2\nmake: *** No rule to make target 'test'.  Stop.", sid="s1"):
    return hook(root, "PostToolUseFailure", {"session_id": sid, "hook_event_name": "PostToolUseFailure",
                                             "tool_name": "Bash", "tool_input": {"command": cmd}, "error": err,
                                             "is_interrupt": False})


def ok(root, cmd, sid="s1"):
    return hook(root, "PostToolUse", {"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                                      "tool_input": {"command": cmd},
                                      "tool_response": {"stdout": "x", "stderr": "", "interrupted": False}})


class TestPieces(unittest.TestCase):
    def test_kind_never_keeps_text(self):
        self.assertEqual(failures.kind_of("Exit code 127\nbash: pytestt: command not found"), "command not found")
        self.assertEqual(failures.kind_of("Exit code 2\nmake: *** No rule to make target 'tests'"),
                         "missing target or script")
        self.assertEqual(failures.kind_of("Exit code 1\nsome secret output"), "exit code 1")

    def test_clean_and_related(self):
        self.assertEqual(failures.clean("make test 2>&1 | tail -20"), "make test")
        self.assertTrue(failures.related("npm test", "pnpm test"))
        self.assertTrue(failures.related("pytest -q", "uv run pytest -q"))
        self.assertTrue(failures.related("make test", "./scripts/ci-test.sh"))
        self.assertTrue(failures.related("make tests", "make test"))
        self.assertFalse(failures.related("make test", "make test"))
        self.assertFalse(failures.related("make test", "git commit -m wip"))
        self.assertFalse(failures.related("make help", "make check"))                 # only the tool in common
        self.assertFalse(failures.related("make help", "make check", ["test"], True))
        self.assertTrue(failures.related("make test", "make check", ["test"], True))  # asked for tests, next action
        self.assertFalse(failures.related("make test", "make check", ["test"], False))
        self.assertEqual(failures.prompt_purpose("Run the tests; token ghp_abc123XYZ"), ["test"])

    def test_look_commands_never_count(self):
        self.assertFalse(failures.is_action("cat Makefile"))
        self.assertFalse(failures.is_action("ls scripts && git status"))
        self.assertTrue(failures.is_action("cd app && make test"))


class TestHookFlow(unittest.TestCase):
    def _proj(self, root):
        os.makedirs(os.path.join(root, "scripts"))
        open(os.path.join(root, "scripts", "ci-test.sh"), "w").write("#!/bin/sh\n")
        open(os.path.join(root, "Makefile"), "w").write("check:\n\t@echo ok\n")

    def test_fail_then_fix_becomes_rule(self):
        with TempProject() as root:
            self._proj(root)
            fail(root, "make test")
            ok(root, "cat Makefile")          # looking around is not the fix
            ok(root, "ls scripts")
            out = ok(root, "./scripts/ci-test.sh")
            self.assertIn("Learned from this failure", out["hookSpecificOutput"]["additionalContext"])
            rs = list(Store(root).load_state()["rules"].values())
            self.assertEqual(len(rs), 1)
            r = rs[0]
            self.assertEqual(r["instruction"], "Run `./scripts/ci-test.sh`, not `make test`")
            self.assertEqual(r["source"]["kind"], "verified_outcome")
            self.assertEqual(r["category"], "command")
            self.assertEqual(r["evidence"], [{"type": "file_exists", "path": "scripts/ci-test.sh"}])
            self.assertIn("missing target or script", r["rationale"])
            md = open(os.path.join(root, "CLAUDE.md")).read()
            self.assertIn("### Verified commands", md)
            self.assertIn("./scripts/ci-test.sh", md)
            # the same fix again is a duplicate, not a second rule
            fail(root, "make test")
            ok(root, "./scripts/ci-test.sh")
            self.assertEqual(len(Store(root).load_state()["rules"]), 1)

    def test_evidence_for_targets(self):
        with TempProject() as root:
            self._proj(root)
            self.assertEqual(failures.evidence_for("make check", root), [{"type": "package_script_exists", "name": "check"}])
            self.assertEqual(failures.evidence_for("make nope", root), [])

    def test_same_tool_needs_prompt_purpose(self):
        with TempProject() as root:
            self._proj(root)
            hook(root, "UserPromptSubmit", {"session_id": "p", "prompt": "/x"})  # slash commands: not learned
            fail(root, "make help", sid="p")
            ok(root, "make check", sid="p")
            self.assertEqual(len(Store(root).load_state()["rules"]), 0)

    def test_make_target_evidence_and_supersede(self):
        with TempProject() as root:
            self._proj(root)
            fail(root, "make tests")
            ok(root, "make test")
            st = Store(root)
            r1 = list(st.load_state()["rules"].values())[0]
            self.assertEqual(r1["evidence"], [])  # make test: no such target in this Makefile (nothing to check)
            fail(root, "make test", sid="s2")
            ok(root, "./scripts/ci-test.sh", sid="s2")
            s = st.load_state()["rules"]
            self.assertEqual(s[r1["id"]]["status"], "superseded")
            live = [r for r in s.values() if r["status"] == "active"]
            self.assertEqual(len(live), 1)
            self.assertIn("ci-test.sh", live[0]["instruction"])

    def test_no_pairing_across_sessions_or_unrelated_or_filtered(self):
        with TempProject() as root:
            self._proj(root)
            fail(root, "make test", sid="a")
            ok(root, "./scripts/ci-test.sh", sid="b")      # other session
            fail(root, "make test", sid="c")
            ok(root, "python3 -c 'print(1)'", sid="c")      # unrelated
            ok(root, "make check | tail -5", sid="c")       # exit status could be tail's
            self.assertEqual(len(Store(root).load_state()["rules"]), 0)

    def test_output_never_persisted(self):
        with TempProject() as root:
            secret_line = "connecting with password hunter2hunter2 ... failed"
            fail(root, "make test", err="Exit code 1\n" + secret_line)
            ok(root, "make check")
            d = os.path.join(root, ".projectdna")
            blob = ""
            for dp, _, fs in os.walk(d):
                for f in fs:
                    blob += open(os.path.join(dp, f)).read()
            self.assertNotIn("hunter2", blob)
            self.assertIn("exit code 1", blob)


if __name__ == "__main__":
    unittest.main()
