import unittest
from _helpers import *  # noqa
from projectdna.sanitize import redact, contains_secret, redact_obj, MARK

# Fake secrets assembled at runtime so this file never holds one literally (./check scans the repo).
GH = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
AWS = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
SK = "sk-" + "ant-" + "api03-abcdefghijklmnopqrstuvwxyz012345"
SLACK = "xo" + "xb-" + "123456789012-abcdefABCDEF"
JWT = "ey" + "JhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
PEM = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA " + "PRIVATE KEY-----"
HIGH = "Zx9" + "Qw7Lm2Np4Rt6Vb8Kc1Hd3Fg5Jk0Sa2De4Wq6Er8"


class TestRedact(unittest.TestCase):
    def test_known_token_shapes(self):
        for s in (GH, AWS, SK, SLACK, JWT, HIGH):
            out = redact("value " + s + " end")
            self.assertNotIn(s, out, s[:6])
            self.assertIn(MARK, out)

    def test_pem(self):
        out = redact("key:\n" + PEM + "\nafter")
        self.assertNotIn("MIIEow", out)
        self.assertIn("after", out)

    def test_name_value_keeps_name(self):
        out = redact("export STRIPE_SECRET_KEY=abc123 && run")
        self.assertIn("STRIPE_SECRET_KEY=" + MARK, out)
        self.assertNotIn("abc123", out)
        self.assertIn("&& run", out)
        self.assertNotIn("hunter2", redact('DB_PASSWORD="hunter2"'))
        self.assertNotIn("hunter2", redact("password: hunter2"))
        self.assertNotIn("s3cr", redact("mytool --token s3cr3tvalue"))

    def test_auth_header_and_bearer(self):
        self.assertNotIn("abcdef123456", redact("curl -H 'Authorization: Basic abcdef123456'"))
        self.assertNotIn("abcdefghijklmnop", redact("Bearer abcdefghijklmnop"))

    def test_url_credentials(self):
        out = redact("git clone https://user:" + "pa55word" + "@example.com/repo.git")
        self.assertNotIn("pa55word", out)
        self.assertIn("example.com/repo.git", out)

    def test_plain_text_untouched(self):
        for s in ("Use pnpm, not npm, for dependencies. Why: lockfile is pnpm.",
                  "Run make test instead of npm test",
                  "src/components/legacy/OldCheckoutPage.tsx",
                  "git checkout 3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a3f",
                  "Leave the billing page alone until the redesign is merged"):
            self.assertEqual(redact(s), s)
            self.assertFalse(contains_secret(s))

    def test_git_sha_survives(self):
        for sha in ("3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a3f", "3F2A9C1D8E7B6A5F4E3D2C1B0A9F8E7D6C5B4A3F",
                    "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"):
            self.assertEqual(redact("fixed in commit " + sha), "fixed in commit " + sha)
        # 41 chars with mixed case is not a SHA: still judged on entropy
        self.assertIn(MARK, redact(HIGH))

    def test_idempotent(self):
        once = redact("API_KEY=" + HIGH + " " + GH)
        self.assertEqual(redact(once), once)
        self.assertFalse(contains_secret(once))

    def test_obj(self):
        out = redact_obj({"a": ["x " + GH], "b": {"c": AWS}, "n": 3})
        self.assertNotIn(GH, str(out))
        self.assertNotIn(AWS, str(out))
        self.assertEqual(out["n"], 3)


if __name__ == "__main__":
    unittest.main()


class TestKnownValues(unittest.TestCase):
    def test_env_file_and_environment_values(self):
        import os, tempfile
        from projectdna import sanitize
        d = tempfile.mkdtemp()
        with open(os.path.join(d, ".env"), "w") as f:
            f.write("# comment\nDB_PASSWORD='tulip-orange-42'\nexport API_SECRET=plainword99 # trailing\n"
                    "APP_ENV=development\nPORT=5432\n")
        with open(os.path.join(d, ".env.example"), "w") as f:
            f.write("DB_PASSWORD=example-only-value\n")
        sanitize.load_known(d, environ={"MY_TOKEN": "simple-token-value", "HOME": "/home/x", "EDITOR": "vim"})
        out = sanitize.redact("the db password is tulip-orange-42, secret plainword99, token simple-token-value "
                              "env development port 5432 example-only-value")
        for v in ("tulip-orange-42", "plainword99", "simple-token-value"):
            self.assertNotIn(v, out)
        for v in ("development", "5432", "example-only-value"):
            self.assertIn(v, out)
        sanitize._KNOWN.clear()
