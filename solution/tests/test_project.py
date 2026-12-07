import os, unittest
from _helpers import TempProject
from projectdna import project, rules
from projectdna.store import Store


def add(st, **kw):
    r = rules.make_rule(dict({"instruction": "Use pnpm, not npm, for dependencies",
                              "rationale": "the lockfile is pnpm", "source": {"author": "Ana", "at": "2026-12-09"}}, **kw))
    st.commit([{"type": "rule_added", "rule_id": r["id"], "data": {"rule": r}}])
    return r


class TestProjection(unittest.TestCase):
    def test_block_added_and_outside_text_untouched(self):
        with TempProject() as root:
            orig = "# My project\n\nHand-written line.\n"
            open(os.path.join(root, "CLAUDE.md"), "w").write(orig)
            st = Store(root)
            r = add(st)
            text = open(os.path.join(root, "CLAUDE.md")).read()
            self.assertTrue(text.startswith(orig))
            block = text[text.index(project.START):]
            self.assertIn("Use pnpm, not npm, for dependencies.", block)
            self.assertIn("Why: the lockfile is pnpm.", block)
            self.assertIn("Source: Ana (developer, said in session), 2026-12-09.", block)
            self.assertIn("Applies: whole repo.", block)
            # retire it: block is removed, file returns to exactly what the person wrote
            st.commit([{"type": "rule_retired", "rule_id": r["id"], "data": {"reason": "x"}}])
            self.assertEqual(open(os.path.join(root, "CLAUDE.md")).read(), orig)

    def test_text_after_block_kept(self):
        with TempProject() as root:
            st = Store(root)
            add(st)
            p = os.path.join(root, "CLAUDE.md")
            open(p, "a").write("\nWritten after.\n")
            add(st, instruction="Run make test, not npm test")
            text = open(p).read()
            self.assertTrue(text.endswith("\nWritten after.\n"))
            self.assertEqual(text.count(project.START), 1)
            self.assertIn("make test", text)

    def test_supersede_replaces_not_appends(self):
        with TempProject() as root:
            st = Store(root)
            old = add(st, instruction="Use npm for dependencies")
            new = rules.make_rule({"instruction": "Use pnpm for dependencies", "supersedes": [old["id"]]})
            st.commit([{"type": "rule_added", "rule_id": new["id"], "data": {"rule": new}},
                       {"type": "rule_superseded", "rule_id": old["id"], "data": {"new_id": new["id"]}}])
            text = open(os.path.join(root, "CLAUDE.md")).read()
            self.assertNotIn("Use npm for", text)
            self.assertIn("Use pnpm for", text)

    def test_duplicates_projected_once(self):
        with TempProject() as root:
            st = Store(root)
            add(st)
            add(st, instruction="use pnpm,  not npm, for dependencies")
            text = open(os.path.join(root, "CLAUDE.md")).read()
            self.assertEqual(text.lower().count("use pnpm, not npm"), 1)

    def test_scoped_rule_goes_to_rules_file_not_claude_md(self):
        with TempProject() as root:
            st = Store(root)
            r = add(st, instruction="Do not touch the old checkout page", scope_paths=["src/legacy/**"],
                    expires_when={"type": "git_tag_exists", "pattern": "v2.4*"})
            self.assertFalse(os.path.exists(os.path.join(root, "CLAUDE.md")))
            d = os.path.join(root, ".claude", "rules")
            files = os.listdir(d)
            self.assertEqual(files, ["projectdna-src-legacy.md"])
            text = open(os.path.join(d, files[0])).read()
            self.assertTrue(text.startswith('---\npaths:\n  - "src/legacy/**"\n---\n'))
            self.assertIn("Ends when: a git tag matching v2.4* exists.", text)
            st.commit([{"type": "rule_retired", "rule_id": r["id"], "data": {}}])
            self.assertEqual(os.listdir(d), [])

    def test_foreign_rules_files_never_touched(self):
        with TempProject() as root:
            d = os.path.join(root, ".claude", "rules")
            os.makedirs(d)
            open(os.path.join(d, "projectdna-mine.md"), "w").write("hand written, no marker\n")
            open(os.path.join(d, "team.md"), "w").write("team rule\n")
            Store(root).commit([])
            self.assertEqual(sorted(os.listdir(d)), ["projectdna-mine.md", "team.md"])

    def test_stale_flagged(self):
        with TempProject() as root:
            st = Store(root)
            r = add(st, instruction="Run tests with scripts/test.sh",
                    evidence=[{"type": "file_exists", "path": "scripts/test.sh"}])
            st.commit([{"type": "rule_marked_stale", "rule_id": r["id"],
                        "data": {"reason": "scripts/test.sh no longer exists"}}])
            text = open(os.path.join(root, "CLAUDE.md")).read()
            self.assertIn("[STALE: scripts/test.sh no longer exists.", text)
            self.assertIn("Run tests with scripts/test.sh.", text)

    def test_commands_section(self):
        with TempProject() as root:
            st = Store(root)
            add(st, instruction="Run tests with make test (npm test has no test script)", category="command",
                source={"kind": "verified_outcome", "at": "2026-12-09"})
            text = open(os.path.join(root, "CLAUDE.md")).read()
            self.assertIn("### Verified commands", text)
            self.assertIn("observed: a command failed, then this worked", text)

    def test_idempotent(self):
        with TempProject() as root:
            st = Store(root)
            add(st)
            add(st, instruction="Leave docs alone", scope_paths=["docs/**"])
            self.assertEqual(project.write_all(root, st.load_state()), [])


if __name__ == "__main__":
    unittest.main()
