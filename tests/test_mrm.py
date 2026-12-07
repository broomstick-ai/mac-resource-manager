import os
import subprocess
import sys
import tempfile
import time
import unittest

os.environ["MRM_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mrm  # noqa: E402
from mrm import core  # noqa: E402



def sleeper(seconds=30):
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])


class T(unittest.TestCase):
    def setUp(self):
        with core._tx() as c:
            c.execute("DELETE FROM leases")
            c.execute("DELETE FROM capacity")
            c.execute("DELETE FROM served")
        mrm.set_capacity("ram_gb", 100)

    def test_grant_and_release(self):
        a = mrm.acquire(gpu=1, ram_gb=40)
        self.assertTrue(a.held())
        self.assertIsNone(mrm.acquire(gpu=1, wait=False))
        b = mrm.acquire(ram_gb=60, wait=False)
        self.assertIsNotNone(b)
        self.assertIsNone(mrm.acquire(ram_gb=1, wait=False))
        a.release()
        self.assertIsNotNone(mrm.acquire(gpu=1, ram_gb=40, wait=False))

    def test_too_big_or_unknown(self):
        with self.assertRaises(ValueError):
            mrm.acquire(ram_gb=101)
        with self.assertRaises(ValueError):
            mrm.acquire(warp_drive=1)

    def test_priority_then_age(self):
        holder, low, high = sleeper(), sleeper(), sleeper()
        try:
            h = mrm.acquire(gpu=1, pid=holder.pid)
            with core._tx() as c:
                for pid, prio in ((low.pid, 0), (high.pid, 5)):
                    c.execute("INSERT INTO leases(pid,name,priority,resources,state,created) VALUES(?,?,?,?, 'waiting', ?)",
                              (pid, "w", prio, '{"gpu": 1.0}', time.time()))
            self.assertEqual(h.wanted_by(), 5)
            h.release()
            held = [r for r in mrm.status()["leases"] if r["state"] == "held"]
            self.assertEqual([r["pid"] for r in held], [high.pid])
        finally:
            for p in (holder, low, high):
                p.kill()

    def test_no_jumping_a_blocked_waiter(self):
        holder, big = sleeper(), sleeper()
        try:
            mrm.acquire(ram_gb=80, pid=holder.pid)
            with core._tx() as c:
                c.execute("INSERT INTO leases(pid,name,priority,resources,state,created) VALUES(?,?,?,?, 'waiting', ?)",
                          (big.pid, "big", 0, '{"ram_gb": 60.0}', time.time()))
            self.assertIsNone(mrm.acquire(ram_gb=10, wait=False))  # would fit, but the big one asked first
            self.assertIsNotNone(mrm.acquire(gpu=1, wait=False))     # a different resource is not held up
        finally:
            holder.kill(); big.kill()

    def test_dead_holder_frees_the_lease(self):
        p = sleeper()
        mrm.acquire(gpu=1, pid=p.pid)
        self.assertIsNone(mrm.acquire(gpu=1, wait=False))
        p.kill(); p.wait()
        self.assertIsNotNone(mrm.acquire(gpu=1, wait=False))

    def test_waits_until_free(self):
        p = sleeper(0.6)
        mrm.acquire(gpu=1, pid=p.pid)
        t = time.time()
        self.assertIsNotNone(mrm.acquire(gpu=1, timeout=10))
        self.assertGreater(time.time() - t, 0.3)
        p.wait()

    def test_woken_at_once_without_polling(self):
        import threading
        a = mrm.acquire(gpu=1)
        got = {}
        th = threading.Thread(target=lambda: got.setdefault("t", (mrm.acquire(gpu=1, timeout=20), time.time())))
        th.start(); time.sleep(0.5)
        t = time.time(); a.release(); th.join()
        self.assertIsNotNone(got["t"][0])
        self.assertLess(got["t"][1] - t, 0.2)

    def test_groups_take_turns(self):
        holder, a2, b1 = sleeper(), sleeper(), sleeper()
        try:
            h = mrm.acquire(gpu=1, pid=holder.pid, group="a")       # group a was just served
            with core._tx() as c:
                for pid, g in ((a2.pid, "a"), (b1.pid, "b")):         # a asked first, b second
                    c.execute("INSERT INTO leases(pid,name,priority,resources,state,created,grp) VALUES(?,?,?,?, 'waiting', ?, ?)",
                              (pid, "w", 0, '{"gpu": 1.0}', time.time(), g))
                    time.sleep(0.01)
            h.release()
            held = [r for r in mrm.status()["leases"] if r["state"] == "held"]
            self.assertEqual([r["pid"] for r in held], [b1.pid])
        finally:
            for p in (holder, a2, b1):
                p.kill()

    def test_cli_run(self):
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        r = subprocess.run([sys.executable, "-m", "mrm.cli", "run", "--gpu", "--ram", "10G", "--", sys.executable, "-c", "import sys; sys.exit(7)"], env=env)
        self.assertEqual(r.returncode, 7)
        self.assertEqual(mrm.status()["used"], {})


if __name__ == "__main__":
    unittest.main()
