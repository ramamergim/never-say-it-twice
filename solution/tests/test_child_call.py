"""The nested `claude -p` call: isolation flags, its own timeout below the hook's, fallback to the queue."""
import json, os, stat, subprocess, sys, tempfile, time, unittest
from _helpers import TempProject

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "main.py")
HOOKS_JSON = os.path.join(os.path.dirname(HOOK), "hooks.json")


def fake_claude(body):
    d = tempfile.mkdtemp()
    p = os.path.join(d, "claude")
    with open(p, "w") as f:
        f.write("#!/bin/sh\n" + body)
    os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
    return d


def run_hook(root, event, payload, path_dir, **env_extra):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=root, PATH=path_dir + os.pathsep + os.environ["PATH"], **env_extra)
    env.pop("PROJECTDNA_CHILD", None)
    t0 = time.time()
    p = subprocess.run([sys.executable, HOOK, event], input=json.dumps(payload), capture_output=True, text=True,
                       env=env, timeout=60)
    return p, time.time() - t0


class TestChildCall(unittest.TestCase):
    def test_timeout_below_hook_timeout(self):
        from projectdna import learn
        hooks = json.load(open(HOOKS_JSON))["hooks"]
        ups = hooks["UserPromptSubmit"][0]["hooks"][0]["timeout"]
        self.assertLess(learn.TIMEOUT, ups)
        self.assertLessEqual(learn.TIMEOUT, 50)

    def test_slow_model_falls_back_to_queue_sanitized(self):
        d = fake_claude("sleep 30\n")
        secret = "ghp_" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6"
        with TempProject() as root:
            p, secs = run_hook(root, "UserPromptSubmit",
                               {"session_id": "s1", "prompt": "Use make release. token " + secret}, d,
                               PROJECTDNA_TIMEOUT="2")
            self.assertLess(secs, 10)
            q = open(os.path.join(root, ".projectdna", "queue.jsonl")).read()
            self.assertIn("make release", q)
            self.assertNotIn(secret, q)

    def test_child_flags_and_env(self):
        out = tempfile.mktemp()
        d = fake_claude('printf "%%s\\n" "$@" > %s\nenv | grep -E "^(PROJECTDNA_CHILD|CLAUDE_CODE_DISABLE_CLAUDE_MDS)=" >> %s\npwd >> %s\nexit 1\n'
                        % (out, out, out))
        with TempProject() as root:
            run_hook(root, "UserPromptSubmit", {"session_id": "s1", "prompt": "hello there"}, d)
            args = open(out).read().splitlines()
        for flag in ("--setting-sources", "--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands",
                     "--tools", "PROJECTDNA_CHILD=1", "CLAUDE_CODE_DISABLE_CLAUDE_MDS=1"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--setting-sources") + 1], "")
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertNotIn(os.path.realpath(root), [os.path.realpath(a) for a in args[-1:]])  # cwd is not the project

    def test_child_env_drops_parent_session_vars(self):
        from projectdna import learn
        old = dict(os.environ)
        try:
            os.environ.update(CLAUDE_CODE_SESSION_ID="x", CLAUDE_CODE_MESSAGING_TOKEN="y", CLAUDE_EFFORT="low",
                              CLAUDECODE="1", CLAUDE_PLUGIN_ROOT="/p", CLAUDE_CONFIG_DIR="/c", ANTHROPIC_API_KEY="k")
            env = learn.child_env()
        finally:
            os.environ.clear()
            os.environ.update(old)
        for k in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_EFFORT", "CLAUDECODE",
                  "CLAUDE_PLUGIN_ROOT"):
            self.assertNotIn(k, env)
        self.assertEqual((env["CLAUDE_CONFIG_DIR"], env["ANTHROPIC_API_KEY"]), ("/c", "k"))
        self.assertEqual((env["PROJECTDNA_CHILD"], env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"]), ("1", "1"))

    def test_drain_respects_budget(self):
        d = fake_claude("sleep 30\n")
        with TempProject() as root:
            from projectdna.store import Store
            st = Store(root)
            for i in range(3):
                st.queue_add({"id": "c-%d" % i, "prompt": "p%d" % i, "excerpt": "", "session": "s"})
            env = {"PROJECTDNA_TIMEOUT": "2"}
            p, secs = run_hook(root, "SessionStart", {"session_id": "s2"}, d, **env)
            self.assertLess(secs, 15)
            self.assertEqual(len(open(st.queue_path).read().splitlines()), 3)  # all kept for later


if __name__ == "__main__":
    unittest.main()
