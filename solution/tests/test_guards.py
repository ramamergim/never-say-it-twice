import unittest
from _helpers import *  # noqa
from projectdna import guards, rules

NPM = {"type": "command", "mode": "enforce", "config": {"executable": "npm", "subcommands": ["install", "i", "add"]}}
MAKE_DEPLOY = {"type": "command", "mode": "enforce", "config": {"executable": "make", "subcommands": ["deploy"]}}
ANY_YARN = {"type": "command", "mode": "enforce", "config": {"executable": "yarn", "subcommands": []}}
LEGACY = {"type": "path_protect", "mode": "enforce", "config": {"globs": ["src/legacy/**"]}}


def m(g, c):
    return guards.matches(g, cmd=c)


class TestCommandMatcher(unittest.TestCase):
    def test_blocks_variants(self):
        for c in ("npm install", "npm i", "npm add left-pad", "npm install --save-dev jest",
                  "npm --silent install x", "npm --prefix web install", "npm i -D x",
                  "cd web && npm install", "cd web; npm i", "sudo npm install -g x", "sudo -u bob npm i",
                  "env CI=1 npm install", "NODE_ENV=test npm install", "time npm install",
                  "/usr/local/bin/npm install", "git pull && npm install && npm test",
                  "echo start | npm install", "bash -c 'npm install'", "(cd web && npm i)",
                  "npm install\nnpm test", 'npm install "left pad"'):
            self.assertTrue(m(NPM, c), c)

    def test_allows_lookalikes(self):
        for c in ("pnpm install", "pnpm i", "pnpm add x", "npx install", "npm test", "npm run install-deps",
                  "npm ci", "echo npm install", "echo 'npm install'", "grep 'npm install' README.md",
                  "git commit -m 'npm install broke'", "cat npm", "mynpm install", "npm-check install",
                  "yarn add x", "ls", ""):
            self.assertFalse(m(NPM, c), c)

    def test_other_guards(self):
        self.assertTrue(m(MAKE_DEPLOY, "make deploy"))
        self.assertTrue(m(MAKE_DEPLOY, "make -C infra deploy"))
        self.assertFalse(m(MAKE_DEPLOY, "make release"))
        self.assertFalse(m(MAKE_DEPLOY, "make deploy-docs"))
        self.assertTrue(m(ANY_YARN, "yarn"))
        self.assertTrue(m(ANY_YARN, "cd x && yarn build"))
        self.assertFalse(m(ANY_YARN, "pnpm build"))

    def test_mode_off_never_matches(self):
        self.assertFalse(guards.matches(dict(NPM, mode="off"), cmd="npm install"))

    def test_unbalanced_quotes_do_not_crash(self):
        self.assertTrue(m(NPM, "npm install 'oops"))


FORCE = {"type": "command", "mode": "enforce",
         "config": {"executable": "git", "subcommands": ["push"], "flags": ["--force", "-f"]}}


class TestFlagGuard(unittest.TestCase):
    def test_force_push(self):
        for c in ("git push --force", "git push -f origin main", "git push origin main --force",
                  "git push --force=true", "git push -fu origin x", "cd repo && git push -f"):
            self.assertTrue(m(FORCE, c), c)
        for c in ("git push", "git push origin main", "git push --force-with-lease", "git fetch -f",
                  "git commit -m 'no --force'", "echo git push -f", "git push origin -- -f"):
            self.assertFalse(m(FORCE, c), c)

    def test_self_test_passes(self):
        g = rules.validate_guard(FORCE)
        self.assertEqual(g["config"]["flags"], ["--force", "-f"])
        self.assertEqual(guards.self_test(g), [])


class TestPathGuard(unittest.TestCase):
    def test_paths(self):
        self.assertTrue(guards.matches(LEGACY, rel="src/legacy/a.ts"))
        self.assertTrue(guards.matches(LEGACY, rel="./src/legacy/deep/b.ts"))
        self.assertFalse(guards.matches(LEGACY, rel="src/new/a.ts"))
        self.assertFalse(guards.matches(LEGACY, rel="src/legacy2/a.ts"))

    def test_rel_path(self):
        self.assertEqual(guards.rel_path("/p/root", "/p/root/src/a.ts"), "src/a.ts")
        self.assertIsNone(guards.rel_path("/p/root", "/etc/passwd"))


class TestSelfTest(unittest.TestCase):
    def test_sound_guards_pass(self):
        for g in (NPM, MAKE_DEPLOY, ANY_YARN, LEGACY):
            self.assertEqual(guards.self_test(rules.validate_guard(g)), [], g)

    def test_bad_supplied_example_rejects(self):
        g = rules.validate_guard(dict(NPM, tests={"block": ["pnpm install"]}))
        self.assertTrue(guards.self_test(g))


if __name__ == "__main__":
    unittest.main()
