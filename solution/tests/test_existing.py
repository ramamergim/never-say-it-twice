import os, unittest
from _helpers import TempProject
from projectdna import existing, learn
from projectdna.store import Store
from test_learn_hooks import hook

CLAUDE = """# Shop

Hand-written note: this is a small demo service.

## Conventions
- Use npm for installing packages.
- Keep functions short and readable.

```
- not this: it is in a code block
```
| a | b |
"""


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text)


def imported(st):
    return {r["instruction"]: r for r in st.load_state()["rules"].values()
            if r["source"]["kind"] == "existing_instruction" and r["status"] in ("active", "stale")}


class TestImport(unittest.TestCase):
    def test_parse_and_sync_idempotent(self):
        with TempProject() as root:
            write(root, "CLAUDE.md", CLAUDE)
            write(root, ".claude/rules/api.md", "---\npaths:\n  - src/api/**\n---\nValidate every request body first.\n")
            st = Store(root)
            hook(root, "SessionStart", {"session_id": "s"})
            im = imported(st)
            self.assertEqual(set(im), {"Hand-written note: this is a small demo service.",
                                       "Use npm for installing packages.", "Keep functions short and readable.",
                                       "Validate every request body first."})
            self.assertEqual(im["Validate every request body first."]["scope"]["paths"], ["src/api/**"])
            self.assertEqual(im["Use npm for installing packages."]["source"]["origin"], "CLAUDE.md line 6")
            n = len(st.read_events())
            hook(root, "SessionStart", {"session_id": "s2"})
            self.assertEqual(len(st.read_events()), n)            # idempotent
            self.assertNotIn("projectdna:start", open(os.path.join(root, "CLAUDE.md")).read())  # never projected
            # the developer deletes a line: its imported rule is retired
            write(root, "CLAUDE.md", CLAUDE.replace("- Keep functions short and readable.\n", ""))
            hook(root, "SessionStart", {"session_id": "s3"})
            self.assertNotIn("Keep functions short and readable.", imported(st))
            write(root, "CLAUDE.md", CLAUDE)  # written back: active again
            hook(root, "SessionStart", {"session_id": "s4"})
            self.assertIn("Keep functions short and readable.", imported(st))

    def test_supersede_replaces_written_line(self):
        with TempProject() as root:
            write(root, "CLAUDE.md", CLAUDE)
            st = Store(root)
            hook(root, "SessionStart", {"session_id": "s"})
            old = imported(st)["Use npm for installing packages."]
            res = {"candidates": [{"op": "supersede", "target_id": old["id"], "instruction": "Use pnpm, not npm",
                                   "rationale": "the lockfile is pnpm-lock.yaml", "author_kind": "explicit_user"}]}
            notes = learn.apply(st, st.load_state(), res, session="s", author="Ana")
            self.assertIn("Replaced the line in CLAUDE.md", notes[0])
            md = open(os.path.join(root, "CLAUDE.md")).read()
            self.assertNotIn("Use npm for installing packages.", md)
            self.assertIn("Keep functions short and readable.", md)          # the rest untouched
            self.assertIn("- not this: it is in a code block", md)
            self.assertIn("Use pnpm, not npm", md)
            self.assertEqual(md.count("npm for"), 0)
            s = st.load_state()["rules"]
            self.assertEqual(s[old["id"]]["status"], "superseded")
            ev = [e for e in st.read_events() if e["type"] == "rule_superseded"][0]
            self.assertEqual(ev["data"]["removed_line"], "- Use npm for installing packages.")
            hook(root, "SessionStart", {"session_id": "s2"})                   # stable afterwards
            self.assertEqual(sum(1 for r in st.load_state()["rules"].values() if r["status"] == "active"
                                 and "npm" in r["instruction"]), 1)

    def test_empty_heading_removed_with_last_line(self):
        with TempProject() as root:
            text = ("# Shop\n\nA small demo service.\n\n## How we work\n- Deploy with make deploy.\n\n"
                    "## Style\n- Keep functions short and readable.\n")
            write(root, "CLAUDE.md", text)
            st = Store(root)
            hook(root, "SessionStart", {"session_id": "s"})
            im = imported(st)
            learn.apply(st, st.load_state(), {"candidates": [{"op": "retire", "author_kind": "explicit_user",
                        "target_id": im["Deploy with make deploy."]["id"]}]})
            md = open(os.path.join(root, "CLAUDE.md")).read()
            self.assertEqual(md, "# Shop\n\nA small demo service.\n\n## Style\n- Keep functions short and readable.\n")
            # a heading that keeps other content stays
            write(root, "CLAUDE.md", "## Style\n- Keep functions short and readable.\n- Name things clearly please.\n")
            hook(root, "SessionStart", {"session_id": "s2"})
            k = imported(st)["Keep functions short and readable."]
            learn.apply(st, st.load_state(), {"candidates": [{"op": "retire", "author_kind": "explicit_user", "target_id": k["id"]}]})
            self.assertEqual(open(os.path.join(root, "CLAUDE.md")).read(), "## Style\n- Name things clearly please.\n")
            # last line under the last heading, followed by our block: heading goes, block stays
            write(root, "CLAUDE.md", "# T\n\n## Notes\n- Name things clearly please.\n\n<!-- projectdna:start -->\nx\n<!-- projectdna:end -->\n")
            hook(root, "SessionStart", {"session_id": "s3"})
            k = imported(st)["Name things clearly please."]
            learn.apply(st, st.load_state(), {"candidates": [{"op": "retire", "author_kind": "explicit_user", "target_id": k["id"]}]})
            self.assertEqual(open(os.path.join(root, "CLAUDE.md")).read(), "# T\n")  # empty block not rendered
        lines = ["# T", "", "## Notes", "", "<!-- projectdna:start -->", "x", "<!-- projectdna:end -->"]
        self.assertEqual(existing._drop_empty_heading(lines, 3),
                         ["# T", "", "<!-- projectdna:start -->", "x", "<!-- projectdna:end -->"])

    def test_retire_removes_line_and_ambiguous_is_left_alone(self):
        with TempProject() as root:
            write(root, "CLAUDE.md", CLAUDE + "\n- Use npm for installing packages.\n")  # written twice
            st = Store(root)
            hook(root, "SessionStart", {"session_id": "s"})
            old = imported(st)["Use npm for installing packages."]
            res = {"candidates": [{"op": "retire", "author_kind": "explicit_user", "target_id": old["id"], "rationale": ""}]}
            notes = learn.apply(st, st.load_state(), res, session="s")
            self.assertIn("update it there", notes[0])                          # ambiguous: not edited
            self.assertEqual(open(os.path.join(root, "CLAUDE.md")).read().count("Use npm for installing"), 2)
            k = imported(st)["Keep functions short and readable."]
            notes = learn.apply(st, st.load_state(), {"candidates": [{"op": "retire", "author_kind": "explicit_user", "target_id": k["id"]}]})
            self.assertIn("Removed from CLAUDE.md", notes[0])
            self.assertNotIn("Keep functions short", open(os.path.join(root, "CLAUDE.md")).read())


if __name__ == "__main__":
    unittest.main()
