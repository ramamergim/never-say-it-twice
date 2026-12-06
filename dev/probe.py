#!/usr/bin/env python3
"""Phase-0 probe: logs the SHAPE of hook input (field names, types, lengths), never values.

Only hook_event_name and tool_name are recorded verbatim (they are fixed enums, not user data).
Output: /tmp/projectdna-probe.jsonl. Remove this hook once phase 0 is done.
"""
import json, os, subprocess, sys, time

LOG = "/tmp/projectdna-probe.jsonl"


def shape(v, depth=0):
    if isinstance(v, dict):
        if depth >= 3:
            return {"type": "dict", "len": len(v)}
        return {"type": "dict", "keys": {k: shape(x, depth + 1) for k, x in v.items()}}
    if isinstance(v, list):
        return {"type": "list", "len": len(v), "item": shape(v[0], depth + 1) if v else None}
    if isinstance(v, str):
        return {"type": "str", "len": len(v)}
    if isinstance(v, bool):
        return {"type": "bool"}
    if isinstance(v, (int, float)):
        return {"type": type(v).__name__, "nonzero": v != 0}
    return {"type": type(v).__name__}


def main():
    if os.environ.get("PROJECTDNA_CHILD") == "1":
        return
    raw = sys.stdin.read()
    rec = {"t": time.time()}
    try:
        data = json.loads(raw)
        rec["event"] = data.get("hook_event_name")
        rec["tool"] = data.get("tool_name")
        rec["shape"] = shape(data)
        # A boolean, not a value: is there an InstructionsLoaded file under .claude/rules?
        err = data.get("error")
        if isinstance(err, str):
            import re
            m = re.match(r"\s*(Exit code|exit code)\s+(\d+)", err)
            rec["error_prefix_exit_code"] = int(m.group(2)) if m else None
        fp = data.get("file_path") or ""
        if fp:
            rec["file_is_rules"] = "/.claude/rules/" in fp
            rec["file_basename_len"] = len(os.path.basename(fp))
            rec["load_reason"] = data.get("load_reason")
        if rec["event"] == "UserPromptSubmit" and os.environ.get("PROBE_CLAUDE_P") == "1":
            t0 = time.time()
            env = dict(os.environ, PROJECTDNA_CHILD="1")
            try:
                p = subprocess.run(["claude", "-p", "--model", "haiku", "Reply with exactly: PONG"],
                                   capture_output=True, text=True, timeout=45, env=env,
                                   stdin=subprocess.DEVNULL)
                rec["claude_p"] = {"rc": p.returncode, "ok": "PONG" in p.stdout,
                                   "out_len": len(p.stdout), "err_len": len(p.stderr),
                                   "secs": round(time.time() - t0, 1)}
            except Exception as e:  # noqa
                rec["claude_p"] = {"error": type(e).__name__, "secs": round(time.time() - t0, 1)}
    except Exception as e:  # noqa
        rec["error"] = type(e).__name__
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
