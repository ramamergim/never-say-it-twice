import json, os, subprocess, unittest
from _helpers import TempProject
from projectdna import conditions, revalidate, rules
from projectdna.store import Store
from test_learn_hooks import hook


def git(root, *a):
    subprocess.run(["git", "-C", root] + list(a), check=True, capture_output=True)


def init_git(root):
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "T")
    open(os.path.join(root, "f"), "w").write("x")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "i")


def add(st, **kw):
    r = rules.make_rule(dict({"instruction": "Leave src/legacy alone"}, **kw))
    st.commit([{"type": "rule_added", "rule_id": r["id"], "data": {"rule": r}}])
    return r["id"]


class TestEvaluate(unittest.TestCase):
    def test_files_json_scripts_dates(self):
        with TempProject() as root:
            os.makedirs(os.path.join(root, "scripts"))
            open(os.path.join(root, "scripts/test.sh"), "w").write("")
            json.dump({"scripts": {"test": "x"}, "engines": {"node": "20.x"}}, open(os.path.join(root, "package.json"), "w"))
            open(os.path.join(root, "Makefile"), "w").write("lint:\n\techo\nX := 1\n")
            ev = lambda a: conditions.evaluate(a, root, today="2026-12-09")
            self.assertTrue(ev({"type": "file_exists", "path": "scripts/test.sh"}))
            self.assertFalse(ev({"type": "file_exists", "path": "scripts/nope.sh"}))
            self.assertTrue(ev({"type": "file_missing", "path": "scripts/nope.sh"}))
            self.assertTrue(ev({"type": "json_field_matches", "file": "package.json", "field": "engines.node", "pattern": "^20"}))
            self.assertFalse(ev({"type": "json_field_matches", "file": "package.json", "field": "engines.deno", "pattern": "."}))
            self.assertIsNone(ev({"type": "json_field_matches", "file": "missing.json", "field": "a", "pattern": "."}))
            self.assertTrue(ev({"type": "package_script_exists", "name": "test"}))
            self.assertTrue(ev({"type": "package_script_exists", "name": "lint"}))
            self.assertFalse(ev({"type": "package_script_exists", "name": "X"}))  # a variable, not a target
            self.assertFalse(ev({"type": "package_script_exists", "name": "deploy"}))
            self.assertTrue(ev({"type": "date_after", "date": "2026-12-01"}))
            self.assertFalse(ev({"type": "date_after", "date": "2027-01-01"}))

    def test_unknown(self):
        with TempProject() as root:  # no git, no manifests
            self.assertIsNone(conditions.evaluate({"type": "git_tag_exists", "pattern": "v1*"}, root))
            self.assertIsNone(conditions.evaluate({"type": "package_script_exists", "name": "test"}, root))

    def test_git_tags(self):
        with TempProject() as root:
            init_git(root)
            a = {"type": "git_tag_exists", "pattern": "v2.4*"}
            self.assertFalse(conditions.evaluate(a, root))
            git(root, "tag", "v2.4.0")
            self.assertTrue(conditions.evaluate(a, root))


class TestCheck(unittest.TestCase):
    def test_expiry_retires_unknown_stays(self):
        with TempProject() as root:
            st = Store(root)
            rid = add(st, expires_when={"type": "git_tag_exists", "pattern": "v2*"}, scope_paths=["src/legacy/**"])
            self.assertEqual(revalidate.check(st, st.load_state()), [])  # no git yet: UNKNOWN
            self.assertEqual(st.load_state()["rules"][rid]["status"], "active")
            init_git(root)
            self.assertEqual(revalidate.check(st, st.load_state()), [])  # FALSE: stays
            git(root, "tag", "v2.0")
            notes = revalidate.check(st, st.load_state())
            self.assertIn("v2*", notes[0])
            self.assertEqual(st.load_state()["rules"][rid]["status"], "retired")
            self.assertEqual(os.listdir(os.path.join(root, ".claude", "rules")), [])

    def test_observed_rename_repairs_rule(self):
        with TempProject() as root:
            os.makedirs(os.path.join(root, "scripts"))
            open(os.path.join(root, "scripts/test.sh"), "w").write("")
            st = Store(root)
            rid = add(st, instruction="Run tests with ./scripts/test.sh, never pytest directly",
                      rationale="scripts/test.sh sets up the database", scope_paths=["scripts/test.sh"],
                      evidence=[{"type": "file_exists", "path": "scripts/test.sh"}])
            os.rename(os.path.join(root, "scripts/test.sh"), os.path.join(root, "scripts/run.sh"))
            notes = revalidate.check(st, st.load_state(), renames={"scripts/test.sh": "scripts/run.sh"})
            r = st.load_state()["rules"][rid]
            self.assertEqual(r["status"], "active")
            self.assertEqual(r["instruction"], "Run tests with ./scripts/run.sh, never pytest directly")
            self.assertEqual(r["rationale"], "scripts/run.sh sets up the database")
            self.assertEqual(r["evidence"], [{"type": "file_exists", "path": "scripts/run.sh"}])
            self.assertEqual(r["scope"]["paths"], ["scripts/run.sh"])
            self.assertIn("scripts/test.sh", r["history"][0]["before"]["instruction"])
            self.assertIn("renamed to scripts/run.sh", r["history"][0]["reason"])
            self.assertIn("Updated", notes[0])
            rd = os.path.join(root, ".claude", "rules")
            md = "".join(open(os.path.join(rd, f)).read() for f in os.listdir(rd))
            self.assertNotIn("STALE", md)
            self.assertNotIn("test.sh", md)
            self.assertIn("scripts/run.sh", md)
            self.assertIn("rule_repaired", open(st.events_path).read())

    def test_directory_rename_and_basename_only_text(self):
        with TempProject() as root:
            os.makedirs(os.path.join(root, "tools"))
            open(os.path.join(root, "tools/lint.sh"), "w").write("")
            st = Store(root)
            rid = add(st, instruction="Lint with tools/lint.sh",
                      evidence=[{"type": "file_exists", "path": "tools/lint.sh"}])
            os.rename(os.path.join(root, "tools"), os.path.join(root, "bin"))
            revalidate.check(st, st.load_state(), renames={"tools": "bin"})
            r = st.load_state()["rules"][rid]
            self.assertEqual((r["status"], r["instruction"]), ("active", "Lint with bin/lint.sh"))
            p = rules.repair_patch({"instruction": "Run test.sh before pushing; not latest.sh"},
                                   {"scripts/test.sh": "scripts/check.sh"})
            self.assertEqual(p["instruction"], "Run check.sh before pushing; not latest.sh")

    def test_deleted_or_unobserved_is_stale_then_revalidated(self):
        with TempProject() as root:
            os.makedirs(os.path.join(root, "scripts"))
            open(os.path.join(root, "scripts/test.sh"), "w").write("")
            st = Store(root)
            rid = add(st, instruction="Run tests with scripts/test.sh",
                      evidence=[{"type": "file_exists", "path": "scripts/test.sh"}])
            os.rename(os.path.join(root, "scripts/test.sh"), os.path.join(root, "scripts/run.sh"))
            revalidate.check(st, st.load_state())  # rename not observed: uncertain
            r = st.load_state()["rules"][rid]
            self.assertEqual(r["status"], "stale")
            self.assertEqual(r["stale_reason"], "scripts/test.sh no longer exists")
            self.assertEqual(r["instruction"], "Run tests with scripts/test.sh")  # not rewritten
            self.assertIn("[STALE: scripts/test.sh no longer exists", open(os.path.join(root, "CLAUDE.md")).read())
            # an observed rename to a path that does not exist is not trusted either
            self.assertEqual(revalidate._observed([{"type": "file_exists", "path": "scripts/test.sh"}],
                                                  {"scripts/test.sh": "nowhere.sh"}, root), {})
            os.rename(os.path.join(root, "scripts/run.sh"), os.path.join(root, "scripts/test.sh"))
            revalidate.check(st, st.load_state())
            self.assertEqual(st.load_state()["rules"][rid]["status"], "active")

    def test_git_renames(self):
        with TempProject() as root:
            init_git(root)
            git(root, "mv", "f", "g")
            self.assertEqual(revalidate.git_renames(root), {"f": "g"})
            self.assertEqual(revalidate.git_renames(os.path.join(root, "nope")), {})

    def test_renames_in(self):
        with TempProject() as root:
            os.makedirs(os.path.join(root, "bin"))
            self.assertEqual(revalidate.renames_in("git mv scripts/a.sh scripts/b.sh && echo", root),
                             {"scripts/a.sh": "scripts/b.sh"})
            self.assertEqual(revalidate.renames_in("mv -f a.sh bin", root), {"a.sh": "bin/a.sh"})
            self.assertEqual(revalidate.renames_in("cp a b", root), {})


class TestPostToolHook(unittest.TestCase):
    def test_bash_rename_repairs_and_only_dependents(self):
        with TempProject() as root:
            init_git(root)
            os.makedirs(os.path.join(root, "scripts"))
            open(os.path.join(root, "scripts/test.sh"), "w").write("")
            st = Store(root)
            rid = add(st, instruction="Run tests with scripts/test.sh",
                      evidence=[{"type": "file_exists", "path": "scripts/test.sh"}])
            other = add(st, instruction="Docs need review", evidence=[{"type": "file_exists", "path": "docs/x.md"}])
            hook(root, "SessionStart", {"session_id": "s"})  # docs/x.md missing -> stale; snapshot written
            self.assertEqual(st.load_state()["rules"][other]["status"], "stale")
            os.rename(os.path.join(root, "scripts/test.sh"), os.path.join(root, "scripts/run-tests.sh"))
            out = hook(root, "PostToolUse", {"session_id": "s", "hook_event_name": "PostToolUse", "tool_name": "Bash",
                       "tool_input": {"command": "git mv scripts/test.sh scripts/run-tests.sh"}})
            self.assertIn("renamed to scripts/run-tests.sh", out["hookSpecificOutput"]["additionalContext"])
            r = st.load_state()["rules"][rid]
            self.assertEqual((r["status"], r["instruction"]), ("active", "Run tests with scripts/run-tests.sh"))
            self.assertEqual(st.load_state()["rules"][other]["status"], "stale")  # untouched

    def test_tag_created_in_session_retires(self):
        with TempProject() as root:
            init_git(root)
            st = Store(root)
            rid = add(st, expires_when={"type": "git_tag_exists", "pattern": "v2.0*"},
                      guard={"type": "path_protect", "config": {"globs": ["src/legacy/**"]}, "mode": "enforce"})
            hook(root, "SessionStart", {"session_id": "s"})
            git(root, "tag", "v2.0")
            out = hook(root, "PostToolUseFailure", {"session_id": "s", "hook_event_name": "PostToolUseFailure",
                       "tool_name": "Bash", "tool_input": {"command": "git tag v2.0 && false"}})
            self.assertIn("Retired", out["hookSpecificOutput"]["additionalContext"])
            self.assertEqual(st.load_state()["rules"][rid]["status"], "retired")

    def test_pre_tool_rechecks_expiry_before_blocking(self):
        with TempProject() as root:
            init_git(root)
            st = Store(root)
            rid = add(st, expires_when={"type": "git_tag_exists", "pattern": "v2.0*"},
                      guard={"type": "path_protect", "config": {"globs": ["src/legacy/**"]}, "mode": "enforce"})
            git(root, "tag", "v2.0")  # created outside Claude: no PostToolUse saw it
            out = hook(root, "PreToolUse", {"session_id": "s2", "tool_name": "Edit",
                       "tool_input": {"file_path": os.path.join(root, "src/legacy/a.py")}})
            self.assertNotIn("permissionDecision", out.get("hookSpecificOutput", {}))
            self.assertEqual(st.load_state()["rules"][rid]["status"], "retired")

    def test_edit_of_manifest_rechecks_script_rule(self):
        with TempProject() as root:
            json.dump({"scripts": {"test": "x"}}, open(os.path.join(root, "package.json"), "w"))
            st = Store(root)
            rid = add(st, instruction="Run tests with npm test", evidence=[{"type": "package_script_exists", "name": "test"}])
            json.dump({"scripts": {"unit": "x"}}, open(os.path.join(root, "package.json"), "w"))
            hook(root, "PostToolUse", {"session_id": "s", "hook_event_name": "PostToolUse", "tool_name": "Edit",
                 "tool_input": {"file_path": os.path.join(root, "package.json")}})
            r = st.load_state()["rules"][rid]
            self.assertEqual(r["status"], "stale")
            self.assertIn("no test script", r["stale_reason"])


if __name__ == "__main__":
    unittest.main()
