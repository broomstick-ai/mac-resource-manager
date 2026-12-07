import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

os.environ["MRM_HOME"] = tempfile.mkdtemp()
os.environ["MRM_FAKE_FREE_GB"] = "1000"
os.environ["MRM_FAKE_THERMAL"] = "0"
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
            for tbl in ("served", "settings", "budgets", "history"):
                c.execute("DELETE FROM " + tbl)
        os.environ["MRM_FAKE_FREE_GB"] = "1000"
        os.environ["MRM_FAKE_THERMAL"] = "0"
        mrm.set_capacity("ram_gb", 100)

    def test_grant_and_release(self):
        a = mrm.acquire(gpu=1, ram_gb=40)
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

    def test_backfill_until_the_head_has_waited_long_enough(self):
        holder, big = sleeper(), sleeper()
        try:
            mrm.acquire(ram_gb=80, pid=holder.pid)
            with core._tx() as c:
                c.execute("INSERT INTO leases(pid,name,priority,resources,state,created) VALUES(?,?,?,?, 'waiting', ?)",
                          (big.pid, "big", 0, '{"ram_gb": 60.0}', time.time()))
            small = mrm.acquire(ram_gb=5, wait=False)                 # the big one has only just started waiting
            self.assertIsNotNone(small)
            with core._tx() as c:
                c.execute("UPDATE leases SET created=? WHERE name='big'", (time.time() - 3600,))
            self.assertIsNone(mrm.acquire(ram_gb=5, wait=False))      # now it has first call on memory
            self.assertIsNotNone(mrm.acquire(gpu=1, wait=False))      # a different resource is not held up
        finally:
            holder.kill(); big.kill()

    def test_real_free_memory_counts(self):
        os.environ["MRM_FAKE_FREE_GB"] = "20"
        self.assertIsNone(mrm.acquire(ram_gb=30, wait=False))         # the ledger has room, the machine does not
        self.assertIsNotNone(mrm.acquire(ram_gb=15, wait=False))
        self.assertIsNone(mrm.acquire(ram_gb=10, wait=False))         # 15 is promised and not yet touched

    def test_thermal_gate(self):
        os.environ["MRM_FAKE_THERMAL"] = "2"
        self.assertIsNone(mrm.acquire(gpu=1, wait=False))
        os.environ["MRM_FAKE_THERMAL"] = "1"
        self.assertIsNotNone(mrm.acquire(gpu=1, wait=False))

    def test_auto_amount_from_history(self):
        with self.assertRaises(ValueError):
            mrm.acquire(ram_gb="auto", key="job", wait=False)
        a = mrm.acquire(ram_gb="auto:40", key="job")
        self.assertEqual(a.resources["ram_gb"], 40)
        with core._tx() as c:
            c.execute("UPDATE leases SET peak_ram_gb=20 WHERE id=?", (a.id,))
        a.release()
        self.assertEqual(mrm.suggest("job")["ram_gb"], 23.0)
        b = mrm.acquire(ram_gb="auto:40", key="job")
        self.assertEqual(b.resources["ram_gb"], 23.0)

    def test_budgets(self):
        mrm.budget("mlr", "disk_gb", 100)
        self.assertEqual(mrm.budget("x")[0]["amount"], 100)
        with self.assertRaises(ValueError):
            mrm.budget("other", "disk_gb", 10**7)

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

    def test_cli(self):
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        run = lambda *args: subprocess.run([sys.executable, "-m", "mrm.cli", *args], env=env, capture_output=True, text=True)
        p = sleeper()
        try:
            r = run("acquire", "--pid", str(p.pid), "--gpu", "--ram", "10G")
            self.assertEqual(r.returncode, 0)
            self.assertEqual(run("acquire", "--pid", str(p.pid), "--gpu", "--no-wait").returncode, 75)
            self.assertEqual(json.loads(run("status", "--json").stdout)["used"], {"gpu": 1.0, "ram_gb": 10.0})
            run("release", r.stdout.strip())
            self.assertEqual(mrm.status()["used"], {})
        finally:
            p.kill()


if __name__ == "__main__":
    unittest.main()
