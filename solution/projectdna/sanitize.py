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
_SECRET_NAME = re.compile(r"(?i)(key|token|secret|passw|pwd|credential|auth|private|dsn|database_url|cookie|session)")


def _consider(name, value):
    value = (value or "").strip().strip("'\"")
    if len(value) < 6 or value.lower() in ("true", "false", "null", "none", "changeme"):
        return
    if _SECRET_NAME.search(name or "") or (len(value) >= 16 and _high_entropy(value)):
        _KNOWN.add(value)


def load_known(root=None, environ=None):
    """Collect known secret values from root/.env* files (not .example/.sample/.template) and the environment."""
    for k, v in (environ if environ is not None else os.environ).items():
        _consider(k, v)
    if not root:
        return
    try:
        names = [n for n in os.listdir(root) if n.startswith(".env")
                 and not n.endswith((".example", ".sample", ".template", ".dist"))]
    except OSError:
        return
    for n in names:
        try:
            with open(os.path.join(root, n), errors="replace") as f:
                lines = f.read(200000).splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if line.startswith("export "):
                line = line[7:]
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                _consider(k.strip(), v.split(" #")[0])


def redact(text):
    """Return text with every secret-looking or known secret value replaced by [REDACTED]."""
    if not isinstance(text, str) or not text:
        return text
    out = text
    for v in sorted(_KNOWN, key=len, reverse=True):
        if v in out:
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
