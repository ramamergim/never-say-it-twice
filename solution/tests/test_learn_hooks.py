import json, os, subprocess, sys, unittest
from _helpers import TempProject
from projectdna import learn
from projectdna.store import Store

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "main.py")
GUARD = {"type": "command", "executable": "make", "subcommands": ["deploy"], "alternative": "make release",
         "should_block": ["make deploy"], "should_allow": ["make release"]}


def add_cand(**kw):
    c = {"op": "add", "instruction": "Never run make deploy directly; use make release",
         "rationale": "make deploy skips the changelog", "is_correction": False, "author_kind": "explicit_user",
         "guard": GUARD, "enforce_immediately": False}
    c.update(kw)
    return {"candidates": [c]}


def hook(root, event, payload):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=root)
    env.pop("PROJECTDNA_CHILD", None)
    p = subprocess.run([sys.executable, HOOK, event], input=json.dumps(payload), capture_output=True, text=True,
                       env=env, timeout=20)
    return json.loads(p.stdout) if p.stdout.strip() else {}


def bash(root, cmd):
    out = hook(root, "PreToolUse", {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": cmd}})
    return out.get("hookSpecificOutput", {})


class TestApply(unittest.TestCase):
    def test_add_with_advisory_guard(self):
        with TempProject() as root:
            st = Store(root)
            notes = learn.apply(st, st.load_state(), add_cand(), session="s", author="Ana")
            r = list(st.load_state()["rules"].values())[0]
            self.assertEqual(r["guard"]["mode"], "advisory")
            self.assertEqual(r["source"]["author"], "Ana")
            self.assertIn("Recorded", notes[0])

    def test_enforce_immediately_only_for_explicit_user(self):
        with TempProject() as root:
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand(enforce_immediately=True, author_kind="inferred"))
            self.assertEqual(list(st.load_state()["rules"].values())[0]["guard"]["mode"], "advisory")
        with TempProject() as root:
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand(enforce_immediately=True))
            self.assertEqual(list(st.load_state()["rules"].values())[0]["guard"]["mode"], "enforce")

    def test_bad_guard_rejected_rule_kept(self):
        with TempProject() as root:
            st = Store(root)
            notes = learn.apply(st, st.load_state(), add_cand(guard=dict(GUARD, should_block=["make release"])))
            r = list(st.load_state()["rules"].values())[0]
            self.assertIsNone(r["guard"])
            self.assertTrue(any("Guard not installed" in n for n in notes))

    def test_duplicate_correction_escalates(self):
        with TempProject() as root:
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand())
            rid = list(st.load_state()["rules"])[0]
            learn.apply(st, st.load_state(), {"candidates": [{"op": "duplicate", "target_id": rid, "instruction": "x",
                                                               "is_correction": True, "author_kind": "explicit_user"}]})
            s = st.load_state()
            self.assertEqual(len(s["rules"]), 1)
            self.assertEqual(s["rules"][rid]["guard"]["mode"], "enforce")
            self.assertEqual(s["rules"][rid]["stats"]["corrections"], 1)

    def test_supersede_and_retire(self):
        with TempProject() as root:
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand(enforce_immediately=True))
            rid = list(st.load_state()["rules"])[0]
            learn.apply(st, st.load_state(), {"candidates": [{"op": "supersede", "target_id": rid,
                        "instruction": "make deploy is fine to run directly", "is_correction": False,
                        "author_kind": "explicit_user"}]})
            s = st.load_state()
            self.assertEqual(s["rules"][rid]["status"], "superseded")
            self.assertEqual(s["rules"][rid]["guard"]["mode"], "off")
            text = open(os.path.join(root, "CLAUDE.md")).read()
            self.assertNotIn("Never run make deploy", text)
            new = [r for r in s["rules"].values() if r["status"] == "active"][0]
            learn.apply(st, st.load_state(), {"candidates": [{"op": "retire", "target_id": new["id"],
                        "instruction": "", "is_correction": False, "author_kind": "explicit_user"}]})
            self.assertFalse(os.path.exists(os.path.join(root, "CLAUDE.md")) and
                             "projectdna:start" in open(os.path.join(root, "CLAUDE.md")).read())

    def test_reason_quote_must_be_grounded(self):
        said = "From now on use pnpm instead of npm, the lockfile is pnpm-lock.yaml."
        self.assertEqual(learn.grounded_reason({"rationale": "", "reason_quote": "the lockfile is pnpm-lock.yaml"},
                                               said), "The lockfile is pnpm-lock.yaml")
        self.assertEqual(learn.grounded_reason({"rationale": "", "reason_quote": "npm is slow"}, said), "")
        self.assertEqual(learn.grounded_reason({"rationale": "given", "reason_quote": "x"}, said), "given")

    def test_inferred_never_replaces_or_ends_developer_rules(self):
        with TempProject() as root:
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand(guard=None), session="s")
            rid = list(st.load_state()["rules"])[0]
            for op in ("supersede", "retire"):
                learn.apply(st, st.load_state(), {"candidates": [{"op": op, "target_id": rid, "author_kind": "inferred",
                                                                  "instruction": "Deploy with make ship"}]})
            rs = st.load_state()["rules"]
            self.assertEqual(len(rs), 1)
            self.assertEqual(rs[rid]["status"], "active")

    def test_evidence_false_at_creation_is_dropped(self):
        with TempProject() as root:
            open(os.path.join(root, "package.json"), "w").write("{}")
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand(guard=None, evidence=[
                {"type": "file_exists", "path": "pnpm-lock.yaml"}, {"type": "file_exists", "path": "package.json"}]))
            r = list(st.load_state()["rules"].values())[0]
            self.assertEqual(r["evidence"], [{"type": "file_exists", "path": "package.json"}])

    def test_unknown_target_and_junk_ignored(self):
        with TempProject() as root:
            st = Store(root)
            learn.apply(st, st.load_state(), {"candidates": [{"op": "supersede", "target_id": "r-nope",
                        "instruction": "", "is_correction": False, "author_kind": "explicit_user"}, "junk", None]})
            learn.apply(st, st.load_state(), None)
            self.assertEqual(st.load_state()["rules"], {})


class TestPreToolHook(unittest.TestCase):
    def test_advisory_then_block_then_lookalike_allowed(self):
        with TempProject() as root:
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand(), author="Ana")
            first = bash(root, "make deploy")
            self.assertNotIn("permissionDecision", first)
            self.assertIn("Next time it will be blocked", first["additionalContext"])
            second = bash(root, "cd . && make deploy")
            self.assertEqual(second["permissionDecision"], "deny")
            reason = second["permissionDecisionReason"]
            for part in ("ProjectDNA blocked", "changelog", "Source: Ana", "Instead: make release"):
                self.assertIn(part, reason)
            self.assertEqual(bash(root, "make release"), {})
            self.assertEqual(bash(root, "echo make deploy"), {})
            types = [e["type"] for e in st.read_events()]
            self.assertEqual(types.count("violation_blocked"), 1)
            self.assertIn("guard_escalated", types)

    def test_no_state_is_silent_and_child_guard(self):
        with TempProject() as root:
            self.assertEqual(bash(root, "make deploy"), {})
            self.assertFalse(os.path.exists(os.path.join(root, ".projectdna")))

    def test_internal_error_allows(self):
        with TempProject() as root:
            os.makedirs(os.path.join(root, ".projectdna"))
            open(os.path.join(root, ".projectdna", "state.json"), "w").write('{"rules": {"x": 5}}')
            self.assertEqual(bash(root, "make deploy"), {})
            self.assertTrue(os.path.exists(os.path.join(root, ".projectdna", "errors.log")))

    def test_path_protect_edit(self):
        with TempProject() as root:
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand(instruction="Do not edit src/legacy", guard={
                "type": "path_protect", "globs": ["src/legacy/**"]}, enforce_immediately=True))
            out = hook(root, "PreToolUse", {"session_id": "s", "tool_name": "Edit",
                       "tool_input": {"file_path": os.path.join(root, "src/legacy/a.py")}})
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
            out = hook(root, "PreToolUse", {"session_id": "s", "tool_name": "Edit",
                       "tool_input": {"file_path": os.path.join(root, "src/new/a.py")}})
            self.assertEqual(out, {})

    def test_scoped_rule_injected_once_for_bash(self):
        with TempProject() as root:
            st = Store(root)
            learn.apply(st, st.load_state(), add_cand(instruction="Use the legacy test runner here", guard=None,
                                                      scope_paths=["src/legacy/**"]))
            out = bash(root, "pytest src/legacy/test_a.py")
            self.assertIn("legacy test runner", out["additionalContext"])
            self.assertEqual(bash(root, "pytest src/legacy/test_b.py"), {})
            self.assertEqual(bash(root, "pytest src/new"), {})


if __name__ == "__main__":
    unittest.main()
