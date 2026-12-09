"""Secret redaction. Every string goes through redact() before it is written anywhere or sent to a model.

Rules of thumb:
- Over-redacting is fine; leaking is not. When in doubt, redact.
- A redacted value is replaced by [REDACTED]; the name in front of it (API_KEY=) is kept so the rule still reads.
"""
import math
import os
import re

MARK = "[REDACTED]"

# Patterns whose whole match is a secret.
_WHOLE = [
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
    r"\bsk-(?:ant-)?[A-Za-z0-9_-]{16,}",                 # OpenAI / Anthropic style
    r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}",   # Stripe
    r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{20,}",       # GitHub
    r"\bgithub_pat_[A-Za-z0-9_]{20,}",
    r"\bglpat-[A-Za-z0-9_-]{16,}",                       # GitLab
    r"\bnpm_[A-Za-z0-9]{20,}",
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",                    # AWS access key id
    r"\bxox[abprse]-[A-Za-z0-9-]{8,}",                   # Slack
    r"\bAIza[0-9A-Za-z_-]{30,}",                         # Google API key
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}",  # JWT
    r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}",
]

# Patterns where group 1 is kept and the rest of the match is the secret.
_KEEP_PREFIX = [
    # Authorization: Basic xyz / Authorization: token xyz
    r"(?i)(\bauthorization\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+(?:\s+[^\s,;]+)?)",
    # NAME=value where NAME looks secret-ish (env vars, config keys, CLI flags)
    r"(?i)(\b[A-Za-z0-9_.-]*(?:key|token|secret|passw(?:or)?d|pwd|credential)"
    r"[A-Za-z0-9_.-]*[\"']?\s*(?:=|:)\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;&|]+)",
    # --password xyz / --token=xyz
    r"(?i)(--?(?:password|passwd|token|secret|api-key|apikey|key)(?:=|\s+))(?:\"[^\"]*\"|'[^']*'|[^\s]+)",
    # credentials in a URL (scheme, user, colon, password, at-sign): keep the scheme, redact the rest
    r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s:@]+:[^/\s@]+(?=@)",
]

_WHOLE_RE = [re.compile(p) for p in _WHOLE]
_KEEP_RE = [re.compile(p) for p in _KEEP_PREFIX]
_TOKEN_RE = re.compile(r"[A-Za-z0-9+/_=-]{32,}")
_GIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")  # commit hashes are evidence, not secrets


def _entropy(s):
    counts = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    n = float(len(s))
    return -sum(c / n * math.log(c / n, 2) for c in counts.values())


def _high_entropy(tok):
    """A long token mixing upper, lower and digits with high entropy: likely a key."""
    if _GIT_SHA_RE.match(tok):
        return False
    has_u = any(c.isupper() for c in tok)
    has_l = any(c.islower() for c in tok)
    has_d = any(c.isdigit() for c in tok)
    if not (has_d and (has_u or has_l)):
        return False
    if not (has_u and has_l) and len(tok) < 40:
        return False
    return _entropy(tok) >= 4.2


# Literal secret values known for this run: values of secret-named keys in the project's .env files and in
# this process's environment. Plain passwords match no pattern, so they are redacted by value. Kept in
# memory only, never written anywhere.
_KNOWN = set()
_SECRET_NAME = re.compile(r"(?i)(key|token|secret|passw|pass(?![a-z])|pwd|credential|auth|private|dsn|database_url|cookie|session)")


_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".projectdna", "vendor"}
_SAFE_VALUE = re.compile(r"^(?:\d+(?:\.\d+)*|[a-z]+(?:[-_][a-z]+)*|https?://[^@\s]+)$")


def _consider(name, value, from_env_file=False):
    value = (value or "").strip().strip("'\"").strip()
    if not value or value.lower() in ("true", "false", "null", "none", "changeme", "yes", "no"):
        return
    secret_name = bool(_SECRET_NAME.search(name or ""))
    if secret_name and len(value) >= 4:  # short passwords too: matched on word boundaries in redact()
        _KNOWN.add(value)
    elif len(value) >= 16 and _high_entropy(value):
        _KNOWN.add(value)
    elif from_env_file and len(value) >= 8 and not _SAFE_VALUE.match(value):
        # a .env value under an unexpected name (DB_PASS2, STRIPE_LIVE, ...): anything that is not a plain
        # word, number or credential-free URL is treated as a secret. Over-redacting is fine.
        _KNOWN.add(value)
    if "\n" in value:  # multi-line credential: also every substantial line on its own
        for part in value.splitlines():
            if len(part.strip()) >= 8:
                _KNOWN.add(part.strip())


def env_files(root, max_depth=4):
    """.env files anywhere in the project (not examples/templates), skipping dependency and VCS folders."""
    out = []
    root = os.path.abspath(root)
    for d, dirs, files in os.walk(root):
        depth = d[len(root):].count(os.sep)
        dirs[:] = [x for x in dirs if x not in _SKIP_DIRS and depth < max_depth]
        for n in files:
            if n.startswith(".env") and not n.endswith((".example", ".sample", ".template", ".dist")):
                out.append(os.path.join(d, n))
        if len(out) > 50:
            break
    return out


def parse_env(text):
    """[(name, value)] from .env text, with quoted values that span several lines."""
    out, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if line.startswith("export "):
            line = line[7:]
        if "=" not in line or line.startswith("#"):
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if v[:1] in ("'", '"') and (len(v) == 1 or not v.endswith(v[0])):
            q, parts = v[0], [v[1:]]
            while i < len(lines):
                parts.append(lines[i])
                i += 1
                if lines[i - 1].rstrip().endswith(q):
                    parts[-1] = lines[i - 1].rstrip()[:-1]
                    break
            v = "\n".join(parts)
        else:
            v = v.split(" #")[0]
        out.append((k.strip(), v))
    return out


def load_known(root=None, environ=None):
    """Collect known secret values from the project's .env files (any depth, not examples) and the environment."""
    for k, v in (environ if environ is not None else os.environ).items():
        _consider(k, v)
    if not root:
        return
    try:
        paths = env_files(root)
    except OSError:
        return
    for path in paths:
        try:
            with open(path, errors="replace") as f:
                text = f.read(200000)
        except OSError:
            continue
        for k, v in parse_env(text):
            _consider(k, v, from_env_file=True)


def redact(text):
    """Return text with every secret-looking or known secret value replaced by [REDACTED]."""
    if not isinstance(text, str) or not text:
        return text
    out = text
    for v in sorted(_KNOWN, key=len, reverse=True):
        if v in out:
            if len(v) < 8:  # short value: only as a whole token, so ordinary words are not cut up
                out = re.sub(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(v), MARK, out)
            else:
                out = out.replace(v, MARK)
    for rx in _WHOLE_RE:
        out = rx.sub(MARK, out)
    for rx in _KEEP_RE:
        out = rx.sub(lambda m: m.group(1) + MARK, out)
    out = _TOKEN_RE.sub(lambda m: MARK if _high_entropy(m.group(0)) else m.group(0), out)
    return out


def contains_secret(text):
    return isinstance(text, str) and redact(text) != text


def redact_obj(obj):
    """Redact every string inside dicts/lists (keys are kept as they are)."""
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, tuple):
        return tuple(redact_obj(x) for x in obj)
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj
