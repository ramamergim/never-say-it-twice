"""Guards: declarative checks run in PreToolUse. Two types, no generated code.

    command       {"executable": "npm", "subcommands": ["install", "i", "add"]}   (empty list = any use)
    path_protect  {"globs": ["src/legacy/**"]}

Command matching works on parsed shell segments, never on substrings:
"pnpm install" does not match npm, "echo npm install" does not match, "sudo npm i x" and
"cd web && npm install" do.
"""
import fnmatch
import os
import re
import shlex

from . import conditions

_OPS = {"&&", "||", ";", "|", "&", "|&", ";;", "(", ")", "\n"}
_WRAPPERS = {"sudo", "doas", "time", "command", "nohup", "exec", "nice", "builtin", "env"}
_SHELLS = {"sh", "bash", "zsh", "dash"}


def _tokens(cmd):
    try:
        lx = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
        lx.whitespace_split = True
        lx.commenters = ""
        return list(lx)
    except ValueError:  # unbalanced quotes: fall back to a plain split
        return cmd.replace("&&", " ; ").replace("||", " ; ").replace("|", " ; ").replace(";", " ; ").split()


def segments(cmd):
    """Split a shell command into simple commands (token lists) at && || ; | & and parentheses."""
    out, cur = [], []
    for t in _tokens(cmd or ""):
        if t in _OPS or (t and set(t) <= set(";&|()")):
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    return out


def _is_assign(t):
    return "=" in t and not t.startswith("-") and t.split("=", 1)[0].replace("_", "").isalnum()


def strip_prefix(seg):
    """Drop sudo/env/time wrappers and VAR=value assignments in front of the real executable."""
    i = 0
    while i < len(seg):
        t = seg[i]
        if _is_assign(t):
            i += 1
            continue
        if t in _WRAPPERS:
            i += 1
            # wrapper flags, e.g. sudo -u bob / env -i / nice -n 5
            while i < len(seg) and seg[i].startswith("-"):
                flag = seg[i]
                i += 1
                if t in ("sudo", "doas", "nice") and flag in ("-u", "-g", "-n", "-C") and i < len(seg):
                    i += 1
            continue
        break
    return seg[i:]


def simple_commands(cmd, depth=0):
    """Yield (executable, args) for every simple command, including those inside sh -c '...'."""
    for seg in segments(cmd):
        seg = strip_prefix(seg)
        if not seg:
            continue
        exe = os.path.basename(seg[0])
        args = seg[1:]
        if exe in _SHELLS and "-c" in args and depth < 2:
            i = args.index("-c")
            if i + 1 < len(args):
                for sc in simple_commands(args[i + 1], depth + 1):
                    yield sc
            continue
        yield exe, args


def _subcommand_candidates(args):
    """The first non-flag argument; also the next one if the first may be the value of a flag (--prefix dir install)."""
    out = []
    prev_flag = False
    for a in args:
        if a.startswith("-"):
            prev_flag = "=" not in a
            continue
        out.append(a)
        if not prev_flag or len(out) == 2:
            break
        prev_flag = False
    return out


def _has_flag(args, flags):
    """True if any of the flags is present: --force, --force=x, or -f inside a short-flag cluster like -fu."""
    for a in args:
        if a == "--":
            break
        for f in flags:
            if a == f or (f.startswith("--") and a.startswith(f + "=")):
                return True
            if len(f) == 2 and f[0] == "-" and f[1] != "-" and re.match(r"^-[A-Za-z]+$", a) and f[1] in a[1:]:
                return True
    return False


def command_matches(config, cmd):
    exe = config.get("executable")
    subs = config.get("subcommands") or []
    flags = config.get("flags") or []
    for e, args in simple_commands(cmd):
        if e != exe:
            continue
        if subs and not any(c in subs for c in _subcommand_candidates(args)):
            continue
        if flags and not _has_flag(args, flags):
            continue
        return True
    return False


def rel_path(root, path):
    """Project-relative posix path, or None if outside the project."""
    if not path:
        return None
    if os.path.isabs(path):
        try:
            rp = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
        except ValueError:
            return None
    else:
        rp = path
    return conditions.norm_path(rp)


def path_matches(config, rel):
    rel = conditions.norm_path(rel or "")
    if not rel:
        return False
    for g in config.get("globs", []):
        if fnmatch.fnmatchcase(rel, g):
            return True
        base = g
        for suffix in ("/**", "/*"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
        if not any(c in base for c in "*?[") and (rel == base or rel.startswith(base + "/")):
            return True
    return False


def matches(guard, cmd=None, rel=None):
    if not guard or guard.get("mode") not in ("advisory", "enforce"):
        return False
    if guard["type"] == "command" and cmd is not None:
        return command_matches(guard["config"], cmd)
    if guard["type"] == "path_protect" and rel is not None:
        return path_matches(guard["config"], rel)
    return False


def generated_tests(guard):
    """Examples every guard of this shape must get right."""
    if guard["type"] == "command":
        exe = guard["config"]["executable"]
        sub = (guard["config"]["subcommands"] or [""])[0]
        flags = guard["config"].get("flags") or []
        base = (exe + " " + sub).strip()
        x = (base + " " + flags[0]) if flags else base
        block = [x + " some-arg", "sudo " + x + " --other", "cd sub && " + x, "FOO=1 " + x]
        allow = ["echo " + x, exe + "x " + x[len(exe) + 1:], "x" + x, "grep '%s' notes.txt" % x]
        if sub:
            allow.append(exe + " zz-unrelated-subcommand" + ((" " + flags[0]) if flags else ""))
        if flags:
            allow.append(base + " some-arg")
        return block, allow
    g = guard["config"]["globs"][0]
    base = g.split("*")[0].rstrip("/") or "x"
    inside = base + "/zz_example.txt" if any(c in g for c in "*?[") else g
    return [inside], ["zz_unrelated_dir/file.txt"]


def self_test(guard):
    """Run generated + supplied examples. Returns a list of failures (empty = guard is sound)."""
    live = dict(guard, mode="enforce")
    block, allow = generated_tests(guard)
    block += guard.get("tests", {}).get("block", [])
    allow += guard.get("tests", {}).get("allow", [])
    fails = []
    for ex in block:
        hit = matches(live, cmd=ex) if guard["type"] == "command" else matches(live, rel=ex)
        if not hit:
            fails.append("should block: " + ex)
    for ex in allow:
        hit = matches(live, cmd=ex) if guard["type"] == "command" else matches(live, rel=ex)
        if hit:
            fails.append("should allow: " + ex)
    return fails


def describe(guard):
    if guard["type"] == "command":
        c = guard["config"]
        return "`%s%s%s`" % (c["executable"], (" " + "|".join(c["subcommands"])) if c["subcommands"] else "",
                             (" " + "|".join(c.get("flags") or [])) if c.get("flags") else "")
    return "editing " + ", ".join(guard["config"]["globs"])
