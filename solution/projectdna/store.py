"""Storage in <project>/.projectdna/:

    events.jsonl   append-only, sanitized events (history + provenance)
    state.json     reduce(events), written atomically (tmp + rename)
    queue.jsonl    sanitized learning candidates waiting for a model call, idempotent by id
    .lock/         mkdir-based lock; broken when older than STALE_LOCK_SECS

Every write goes through redact first. After every commit, heal() scans what we keep for anything
secret-looking and rewrites it redacted.
"""
import contextlib
import json
import os
import time

from . import project, rules
from .sanitize import contains_secret, redact, redact_obj

DIRNAME = ".projectdna"
STALE_LOCK_SECS = 15
LOCK_WAIT_SECS = 8


class LockTimeout(Exception):
    pass


class Store:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.dir = os.path.join(self.root, DIRNAME)
        self.events_path = os.path.join(self.dir, "events.jsonl")
        self.state_path = os.path.join(self.dir, "state.json")
        self.queue_path = os.path.join(self.dir, "queue.jsonl")
        self.lock_path = os.path.join(self.dir, ".lock")

    # ---- setup / lock -------------------------------------------------
    def ensure(self):
        if not os.path.isdir(self.dir):
            os.makedirs(self.dir, exist_ok=True)
        gi = os.path.join(self.dir, ".gitignore")
        if not os.path.exists(gi):
            with open(gi, "w") as f:
                f.write("# ProjectDNA: local working files, never commit\n.lock/\nqueue.jsonl\nsessions/\nerrors.log\n*.tmp\n")

    @contextlib.contextmanager
    def lock(self):
        self.ensure()
        deadline = time.time() + LOCK_WAIT_SECS
        while True:
            try:
                os.mkdir(self.lock_path)
                break
            except FileExistsError:
                try:
                    age = time.time() - os.path.getmtime(self.lock_path)
                except OSError:
                    age = 0
                if age > STALE_LOCK_SECS:
                    try:
                        os.rmdir(self.lock_path)
                    except OSError:
                        pass
                    continue
                if time.time() > deadline:
                    raise LockTimeout(self.lock_path)
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                os.rmdir(self.lock_path)
            except OSError:
                pass

    # ---- low-level IO -------------------------------------------------
    def _atomic_write(self, path, text):
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def _read_jsonl(self, path):
        out = []
        if not os.path.exists(path):
            return out
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue  # a torn last line from a crash: skip it
        return out

    def read_events(self):
        return self._read_jsonl(self.events_path)

    # ---- state --------------------------------------------------------
    def load_state(self):
        try:
            with open(self.state_path) as f:
                st = json.load(f)
            if isinstance(st, dict) and "rules" in st:
                return st
        except (OSError, ValueError):
            pass
        return rules.reduce(self.read_events())

    def _rebuild_and_write(self):
        state = rules.reduce(self.read_events())
        self._atomic_write(self.state_path, json.dumps(state, indent=1, sort_keys=True))
        return state

    # ---- the one write path -------------------------------------------
    def commit(self, events, reproject=True):
        """Append events (sanitized), rebuild state, write it atomically, re-project files.

        events: list of dicts with at least "type"; optional rule_id, session, data.
        Returns the new state.
        """
        with self.lock():
            if events:
                lines = []
                for ev in events:
                    if ev.get("type") not in rules.EVENT_TYPES:
                        raise ValueError("unknown event type: %r" % ev.get("type"))
                    rec = {
                        "id": ev.get("id") or rules.new_id("e"),
                        "type": ev["type"],
                        "at": ev.get("at") or rules.now_iso(),
                        "session": redact(ev.get("session") or ""),
                        "rule_id": ev.get("rule_id"),
                        "data": redact_obj(ev.get("data") or {}),
                    }
                    lines.append(json.dumps(rec, sort_keys=True))
                with open(self.events_path, "a") as f:
                    f.write("\n".join(lines) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
            state = self._rebuild_and_write()
            if reproject:
                project.write_all(self.root, state)
            if self._heal_locked():
                state = self._rebuild_and_write()
                if reproject:
                    project.write_all(self.root, state)
            return state

    # ---- queue --------------------------------------------------------
    def queue_add(self, item):
        """item must have an "id". Idempotent: an id already queued is not added twice."""
        with self.lock():
            existing = {q.get("id") for q in self._read_jsonl(self.queue_path)}
            if item.get("id") in existing:
                return False
            with open(self.queue_path, "a") as f:
                f.write(json.dumps(redact_obj(item), sort_keys=True) + "\n")
            return True

    def queue_take(self):
        """Remove and return everything queued."""
        with self.lock():
            items = self._read_jsonl(self.queue_path)
            if os.path.exists(self.queue_path):
                os.remove(self.queue_path)
            seen, out = set(), []
            for it in items:
                if it.get("id") not in seen:
                    seen.add(it.get("id"))
                    out.append(it)
            return out

    # ---- secret heal --------------------------------------------------
    def _heal_jsonl(self, path):
        items = self._read_jsonl(path)
        cleaned = [redact_obj(x) for x in items]
        if cleaned != items:
            self._atomic_write(path, "".join(json.dumps(x, sort_keys=True) + "\n" for x in cleaned))
            return True
        return False

    def _heal_locked(self):
        """Scan everything we keep. Redact anything secret-looking. True if something changed."""
        changed = False
        for p in (self.events_path, self.queue_path):
            if os.path.exists(p) and self._heal_jsonl(p):
                changed = True
        sess = os.path.join(self.dir, "sessions")
        if os.path.isdir(sess):
            for name in os.listdir(sess):
                fp = os.path.join(sess, name)
                try:
                    with open(fp) as f:
                        data = json.load(f)
                except (OSError, ValueError):
                    continue
                clean = redact_obj(data)
                if clean != data:
                    self._atomic_write(fp, json.dumps(clean))
                    changed = True
        for fp in project.managed_files(self.root):
            try:
                with open(fp) as f:
                    text = f.read()
            except OSError:
                continue
            part = project.managed_part(text, fp)
            if part and contains_secret(part):
                changed = True  # rebuilding from redacted events rewrites it
        return changed

    def heal(self):
        with self.lock():
            if self._heal_locked():
                state = self._rebuild_and_write()
                project.write_all(self.root, state)
                return True
        return False
