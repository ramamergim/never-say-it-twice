import os, subprocess, sys, unittest
from _helpers import TempProject
from projectdna import learn, revalidate, rules
from projectdna.store import Store
from test_learn_hooks import add_cand, bash

CLI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "cli.py")


def cli(root, *args):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=root)
    return subprocess.run([sys.executable, CLI] + list(args), capture_output=True, text=True, env=env).stdout


class TestCli(unittest.TestCase):
    def test_read_only_when_empty(self):
        with TempProject() as root:
            self.assertIn("no rules", cli(root, "health"))
            self.assertIn("no rules", cli(root, "history", "x"))
            self.assertFalse(os.path.exists(os.path.join(root, ".projectdna")))

    def test_history_and_health(self):
        with TempProject() as root:
            os.makedirs(os.path.join(root, "scripts"))
            open(os.path.join(root, "scripts/test.sh"), "w").write("")
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand(), session="s", author="Ana")
            r = rules.make_rule({"instruction": "Run tests with scripts/test.sh",
                                 "evidence": [{"type": "file_exists", "path": "scripts/test.sh"}]})
            st.commit([{"type": "rule_added", "rule_id": r["id"], "data": {"rule": r}}])
            os.rename(os.path.join(root, "scripts/test.sh"), os.path.join(root, "scripts/t.sh"))
            revalidate.check(st, st.load_state(), renames={"scripts/test.sh": "scripts/t.sh"})
            bash(root, "make deploy")
            bash(root, "make deploy")
            before = open(st.events_path).read()
            dep = [x for x in st.load_state()["rules"].values() if "deploy" in x["instruction"]][0]
            for q in (dep["id"], dep["id"][:5], "make deploy"):
                out = cli(root, "history", q)
                self.assertIn(dep["id"], out)
                self.assertIn("created (said by the developer, by Ana)", out)
                self.assertIn("broken (reminded)", out)
                self.assertIn("blocked: `make deploy`", out)
            out = cli(root, "history", "t.sh")
            self.assertIn("repaired: scripts/test.sh was renamed to scripts/t.sh", out)
            self.assertIn("before repaired: \"Run tests with scripts/test.sh\"", out)
            self.assertIn("No rule matches", cli(root, "history", "kubernetes"))
            h = cli(root, "health")
            self.assertIn("Learned rules: 2 active", h)
            self.assertIn("1 enforcing", h)
            self.assertIn("1 reminders, 1 blocks", h)
            self.assertEqual(open(st.events_path).read(), before)  # read-only


if __name__ == "__main__":
    unittest.main()
