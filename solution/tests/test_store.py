import json, os, threading, time, unittest
from _helpers import TempProject
from projectdna import rules
from projectdna.store import Store, LockTimeout
import projectdna.store as store_mod

GH = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


def add(st, **kw):
    r = rules.make_rule(dict({"instruction": "Use pnpm, not npm", "rationale": "lockfile is pnpm"}, **kw))
    st.commit([{"type": "rule_added", "rule_id": r["id"], "data": {"rule": r}}])
    return r


class TestStore(unittest.TestCase):
    def test_commit_rebuilds_state_and_events_append_only(self):
        with TempProject() as root:
            st = Store(root)
            r = add(st)
            add(st, instruction="Never edit generated files", scope_paths=["src/gen/**"])
            evs = st.read_events()
            self.assertEqual([e["type"] for e in evs], ["rule_added", "rule_added"])
            state = json.load(open(st.state_path))
            self.assertEqual(state["rules"][r["id"]]["status"], "active")
            self.assertEqual(state["event_count"], 2)
            self.assertTrue(all(e["id"] and e["at"] for e in evs))

    def test_state_equals_reduce_of_events(self):
        with TempProject() as root:
            st = Store(root)
            r = add(st)
            st.commit([{"type": "violation_attempted", "rule_id": r["id"]}])
            self.assertEqual(st.load_state()["rules"], rules.reduce(st.read_events())["rules"])
            os.remove(st.state_path)  # lost state is rebuilt from events
            self.assertEqual(st.load_state()["rules"][r["id"]]["stats"]["attempts"], 1)

    def test_torn_line_is_skipped(self):
        with TempProject() as root:
            st = Store(root)
            add(st)
            with open(st.events_path, "a") as f:
                f.write('{"type": "rule_add')
            self.assertEqual(len(st.read_events()), 1)

    def test_unknown_event_rejected(self):
        with TempProject() as root:
            with self.assertRaises(ValueError):
                Store(root).commit([{"type": "made_up"}])

    def test_secret_never_written(self):
        with TempProject() as root:
            st = Store(root)
            add(st, instruction="Deploy with TOKEN=" + GH, rationale="key " + GH)
            st.queue_add({"id": "q1", "text": "my key is " + GH})
            for dirpath, _, files in os.walk(root):
                for n in files:
                    with open(os.path.join(dirpath, n)) as f:
                        self.assertNotIn(GH, f.read(), n)

    def test_heal_redacts_planted_secret(self):
        with TempProject() as root:
            st = Store(root)
            add(st)
            with open(st.events_path, "a") as f:  # something bypassed the write path
                r = rules.make_rule({"instruction": "x y z w"})
                r["instruction"] = "leak " + GH
                f.write(json.dumps({"id": "e-x", "type": "rule_added", "at": "", "rule_id": r["id"],
                                    "data": {"rule": r}}) + "\n")
            self.assertTrue(st.heal())
            for p in (st.events_path, st.state_path):
                self.assertNotIn(GH, open(p).read())

    def test_queue_idempotent(self):
        with TempProject() as root:
            st = Store(root)
            self.assertTrue(st.queue_add({"id": "c1", "text": "a"}))
            self.assertFalse(st.queue_add({"id": "c1", "text": "a"}))
            st.queue_add({"id": "c2", "text": "b"})
            self.assertEqual([q["id"] for q in st.queue_take()], ["c1", "c2"])
            self.assertEqual(st.queue_take(), [])


class TestLock(unittest.TestCase):
    def test_concurrent_commits_do_not_lose_events(self):
        with TempProject() as root:
            st = Store(root)
            r = add(st)
            def worker():
                for _ in range(10):
                    Store(root).commit([{"type": "violation_attempted", "rule_id": r["id"]}], reproject=False)
            ts = [threading.Thread(target=worker) for _ in range(4)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(len(st.read_events()), 41)
            self.assertEqual(st.load_state()["rules"][r["id"]]["stats"]["attempts"], 40)

    def test_stale_lock_is_broken(self):
        with TempProject() as root:
            st = Store(root)
            st.ensure()
            os.mkdir(st.lock_path)
            old = time.time() - store_mod.STALE_LOCK_SECS - 5
            os.utime(st.lock_path, (old, old))
            add(st)  # would hang/raise if the stale lock were respected
            self.assertFalse(os.path.exists(st.lock_path))

    def test_fresh_lock_times_out(self):
        with TempProject() as root:
            st = Store(root)
            st.ensure()
            os.mkdir(st.lock_path)
            saved = store_mod.LOCK_WAIT_SECS
            store_mod.LOCK_WAIT_SECS = 0.2
            try:
                with self.assertRaises(LockTimeout):
                    with st.lock():
                        pass
            finally:
                store_mod.LOCK_WAIT_SECS = saved


if __name__ == "__main__":
    unittest.main()
