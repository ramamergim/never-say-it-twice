import unittest
from _helpers import *  # noqa
from projectdna import rules, conditions


def ev(t, rid=None, **data):
    return {"type": t, "rule_id": rid, "data": data, "at": "2026-12-09T00:00:00Z"}


class TestMakeRule(unittest.TestCase):
    def test_missing_rationale_and_author_stay_empty(self):
        r = rules.make_rule({"instruction": "Use pnpm"})
        self.assertEqual(r["rationale"], "")
        self.assertEqual(r["source"]["author"], "")
        self.assertTrue(r["scope"]["global"])

    def test_invalid_parts_dropped(self):
        r = rules.make_rule({"instruction": "Keep it", "scope_paths": ["../etc", "/abs", "./src/x/**"],
                             "evidence": [{"type": "rm_rf"}, {"type": "file_exists", "path": "scripts/t.sh"}],
                             "expires_when": {"type": "date_after", "date": "tomorrow"},
                             "guard": {"type": "command", "config": {"executable": "rm -rf /"}}})
        self.assertEqual(r["scope"]["paths"], ["src/x/**"])
        self.assertEqual(r["evidence"], [{"type": "file_exists", "path": "scripts/t.sh"}])
        self.assertIsNone(r["expires_when"])
        self.assertIsNone(r["guard"])
        self.assertIsNone(rules.make_rule({"instruction": ""}))

    def test_guard_validated(self):
        g = rules.validate_guard({"type": "command", "config": {"executable": "npm", "subcommands": ["install", "i"]},
                                  "mode": "enforce", "alternative": "use pnpm add"})
        self.assertEqual(g["config"], {"executable": "npm", "subcommands": ["install", "i"], "flags": []})
        self.assertEqual(g["mode"], "enforce")
        self.assertIsNone(rules.validate_guard({"type": "path_protect", "config": {"globs": ["../x"]}}))


class TestStripReason(unittest.TestCase):
    def test_reason_said_once(self):
        cases = [
            ("Never run `make deploy` directly; it skips the changelog step. Use `make release` instead.",
             "It skips the changelog step.", "Never run `make deploy` directly. Use `make release` instead."),
            ("Use pnpm instead of npm because the lockfile is pnpm-lock.yaml", "the lockfile is pnpm-lock.yaml",
             "Use pnpm instead of npm"),
            ("Run tests with ./scripts/test.sh since it sets up the test database.",
             "it sets up the test database", "Run tests with ./scripts/test.sh"),
        ]
        for ins, rat, want in cases:
            self.assertEqual(rules.strip_reason(ins, rat).rstrip("."), want.rstrip("."))

    def test_kept_when_not_a_restatement(self):
        ins = "Use make release instead of make deploy."
        self.assertEqual(rules.strip_reason(ins, "make deploy skips the changelog"), ins)
        self.assertEqual(rules.strip_reason(ins, ""), ins)
        self.assertEqual(rules.make_rule({"instruction": "Keep functions short as agreed",
                                          "rationale": "reviews"})["instruction"], "Keep functions short as agreed")


class TestReduce(unittest.TestCase):
    def setUp(self):
        self.old = rules.make_rule({"instruction": "Use npm", "guard": {"type": "command",
                                    "config": {"executable": "pnpm"}}})
        self.new = rules.make_rule({"instruction": "Use pnpm", "supersedes": [self.old["id"]],
                                    "evidence": [{"type": "file_exists", "path": "pnpm-lock.yaml"}],
                                    "expires_when": {"type": "git_tag_exists", "pattern": "v3*"}})

    def test_supersede_retires_rule_and_guard(self):
        s = rules.reduce([ev("rule_added", self.old["id"], rule=self.old),
                          ev("rule_added", self.new["id"], rule=self.new),
                          ev("rule_superseded", self.old["id"], new_id=self.new["id"])])
        o = s["rules"][self.old["id"]]
        self.assertEqual(o["status"], "superseded")
        self.assertEqual(o["superseded_by"], self.new["id"])
        self.assertEqual(o["guard"]["mode"], "off")

    def test_counters_and_escalation(self):
        rid = self.old["id"]
        s = rules.reduce([ev("rule_added", rid, rule=self.old), ev("violation_attempted", rid),
                          ev("guard_escalated", rid), ev("violation_blocked", rid),
                          ev("rule_repeated", rid, is_correction=True), ev("rule_repeated", rid, is_correction=False)])
        r = s["rules"][rid]
        self.assertEqual(r["stats"]["attempts"], 1)
        self.assertEqual(r["stats"]["blocked"], 1)
        self.assertEqual(r["stats"]["corrections"], 1)
        self.assertEqual(r["guard"]["mode"], "enforce")

    def test_stale_then_revalidated(self):
        rid = self.new["id"]
        s = rules.reduce([ev("rule_added", rid, rule=self.new), ev("rule_marked_stale", rid, reason="x moved")])
        self.assertEqual(s["rules"][rid]["status"], "stale")
        self.assertEqual(s["rules"][rid]["stale_reason"], "x moved")
        s = rules.reduce([ev("rule_added", rid, rule=self.new), ev("rule_marked_stale", rid, reason="x"),
                          ev("rule_revalidated", rid)])
        self.assertEqual(s["rules"][rid]["status"], "active")

    def test_deps_index(self):
        s = rules.reduce([ev("rule_added", self.new["id"], rule=self.new)])
        self.assertEqual(s["deps"]["file:pnpm-lock.yaml"], [self.new["id"]])
        self.assertEqual(s["deps"]["git:tags"], [self.new["id"]])
        self.assertEqual(rules.dependents(s, ["file:pnpm-lock.yaml", "file:README.md"]), [self.new["id"]])
        s = rules.reduce([ev("rule_added", self.new["id"], rule=self.new),
                          ev("rule_retired", self.new["id"], reason="done")])
        self.assertEqual(s["deps"], {})  # retired rules leave the index

    def test_script_atom_keys_include_manifest_files(self):
        keys = conditions.atom_keys({"type": "package_script_exists", "name": "test"})
        self.assertIn("script:test", keys)
        self.assertIn("file:package.json", keys)
        self.assertIn("file:Makefile", keys)

    def test_failures(self):
        s = rules.reduce([ev("failure_observed", signature="npm test|.", executable="npm", subcommand="test"),
                          ev("failure_observed", signature="npm test|.")])
        self.assertEqual(s["failures"]["npm test|."]["count"], 2)

    def test_scope_matches(self):
        r = rules.make_rule({"instruction": "Leave it", "scope_paths": ["src/legacy/**", "docs/*.md"]})
        self.assertTrue(rules.scope_matches(r, "src/legacy/a/b.ts"))
        self.assertTrue(rules.scope_matches(r, "./src/legacy/x.ts"))
        self.assertTrue(rules.scope_matches(r, "src/legacy"))
        self.assertTrue(rules.scope_matches(r, "docs/a.md"))
        self.assertFalse(rules.scope_matches(r, "src/new/x.ts"))
        self.assertFalse(rules.scope_matches(r, "src/legacyish/x.ts"))


if __name__ == "__main__":
    unittest.main()
