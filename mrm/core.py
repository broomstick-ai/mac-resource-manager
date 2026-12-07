"""The whole manager: one SQLite file, no daemon.

A lease is a row: who (a process id), what (amounts of named resources), and a priority. Waiting leases
are granted in order of priority, then age. A lease ends when it is released or when its process dies.
Nothing is ever taken away from a running holder (no pre-emption).

Nobody polls. A waiter sleeps in the kernel (kqueue) and is woken when a lease is released or when a
process holding one exits.
"""
import contextlib
import json
import os
import select
import sqlite3
import subprocess
import time
from pathlib import Path

HOME = Path(os.environ.get("MRM_HOME", Path.home() / ".mrm"))


def _bell():
    return HOME / "changed"


def _ring():
    """Tell every waiter that something changed. Waiters sleep in the kernel on this file."""
    with open(_bell(), "a") as f:
        f.write(".")
    if _bell().stat().st_size > 4096:
        open(_bell(), "w").close()


def _sleep_until_change(pids, timeout):
    """Block, without polling, until a lease changes or one of the holding processes exits."""
    _bell().touch()
    fd = os.open(_bell(), os.O_RDONLY)
    kq = select.kqueue()
    try:
        events = [select.kevent(fd, select.KQ_FILTER_VNODE, select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_ATTRIB)]
        for pid in pids:
            events.append(select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD | select.KQ_EV_ONESHOT, select.KQ_NOTE_EXIT))
        try:
            kq.control(events, 0)
        except OSError:  # a holder vanished between reading the table and watching it
            return
        kq.control(None, 1, timeout)
    finally:
        kq.close()
        os.close(fd)


def _db():
    HOME.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(HOME / "state.db", timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS leases(
        id INTEGER PRIMARY KEY, pid INTEGER NOT NULL, name TEXT NOT NULL, priority INTEGER NOT NULL,
        resources TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL, granted REAL, grp TEXT)""")
    c.execute("CREATE TABLE IF NOT EXISTS served(grp TEXT PRIMARY KEY, at REAL NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS capacity(resource TEXT PRIMARY KEY, amount REAL NOT NULL)")
    return c


@contextlib.contextmanager
def _tx():
    c = _db()
    try:
        c.execute("BEGIN IMMEDIATE")
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    finally:
        c.close()


def _ram_gb():
    try:
        return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) / 2**30
    except Exception:
        return 16.0


def _defaults():
    """What this machine has. cpu is logical cores; gpu is one slot; ram_gb leaves room for the system."""
    ram = _ram_gb()
    return {"cpu": float(os.cpu_count() or 1), "gpu": 1.0, "ram_gb": round(ram - max(8.0, ram * 0.125)), "net_mbps": 1000.0}


def capacity(c=None):
    own = c is None
    c = c or _db()
    try:
        cap = _defaults()
        cap.update({r["resource"]: r["amount"] for r in c.execute("SELECT * FROM capacity")})
        return cap
    finally:
        if own:
            c.close()


def set_capacity(resource, amount):
    with _tx() as c:
        if amount is None:
            c.execute("DELETE FROM capacity WHERE resource=?", (resource,))
        else:
            c.execute("INSERT OR REPLACE INTO capacity VALUES(?,?)", (resource, float(amount)))
    _ring()


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a process that has exited but not been collected by its parent still answers the signal
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(stat) and not stat.startswith("Z")


def _settle(c):
    """Drop leases whose process is gone, then grant whatever now fits. Call inside a transaction."""
    rows = c.execute("SELECT * FROM leases").fetchall()
    dead = [r["id"] for r in rows if not _alive(r["pid"])]
    if dead:
        c.execute(f"DELETE FROM leases WHERE id IN ({','.join('?' * len(dead))})", dead)
    cap = capacity(c)
    used = {}
    for r in rows:
        if r["state"] == "held" and r["id"] not in dead:
            for k, v in json.loads(r["resources"]).items():
                used[k] = used.get(k, 0) + v
    blocked = set()  # resources an earlier waiter is still waiting for: nobody behind it may take them
    served = {r["grp"]: r["at"] for r in c.execute("SELECT * FROM served")}
    # priority first; then the group that was served least recently; then whoever asked first
    waiting = sorted((r for r in rows if r["state"] == "waiting" and r["id"] not in dead),
                     key=lambda r: (-r["priority"], served.get(r["grp"], 0.0) if r["grp"] else 0.0, r["created"], r["id"]))
    for r in waiting:
        need = json.loads(r["resources"])
        fits = all(used.get(k, 0) + v <= cap.get(k, 0) + 1e-9 for k, v in need.items())
        if fits and not (blocked & set(need)):
            now = time.time()
            c.execute("UPDATE leases SET state='held', granted=? WHERE id=?", (now, r["id"]))
            if r["grp"]:
                c.execute("INSERT OR REPLACE INTO served VALUES(?,?)", (r["grp"], now))
                served[r["grp"]] = now
            for k, v in need.items():
                used[k] = used.get(k, 0) + v
        else:
            blocked |= set(need)


class Lease:
    def __init__(self, id, resources, priority, name):
        self.id, self.resources, self.priority, self.name = id, resources, priority, name

    def held(self):
        with _tx() as c:
            _settle(c)
            r = c.execute("SELECT state FROM leases WHERE id=?", (self.id,)).fetchone()
        return bool(r) and r["state"] == "held"

    def wanted_by(self):
        """Highest priority among leases waiting for something this one holds, or None.
        Lets a holder choose to finish up and release when something more important is waiting."""
        with _tx() as c:
            _settle(c)
            rows = c.execute("SELECT priority, resources FROM leases WHERE state='waiting'").fetchall()
        p = [r["priority"] for r in rows if set(json.loads(r["resources"])) & set(self.resources)]
        return max(p) if p else None

    def release(self):
        release(self.id)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.release()


def acquire(resources=None, priority=0, name=None, pid=None, wait=True, timeout=None, group=None, **more):
    """Ask for resources, e.g. acquire(gpu=1, ram_gb=31). Blocks until granted.
    wait=False returns None instead of waiting. A request larger than the machine raises ValueError.
    group: among equal priorities, the group served least recently goes first."""
    need = {k: float(v) for k, v in {**(resources or {}), **more}.items() if v}
    cap = capacity()
    for k, v in need.items():
        if k not in cap:
            raise ValueError(f"unknown resource '{k}'. Known: {', '.join(sorted(cap))}. Add one with: mrm capacity {k} AMOUNT")
        if v > cap[k]:
            raise ValueError(f"asked for {v:g} {k} but this machine has {cap[k]:g}")
    pid = pid or os.getpid()
    with _tx() as c:
        id = c.execute("INSERT INTO leases(pid,name,priority,resources,state,created,grp) VALUES(?,?,?,?, 'waiting', ?, ?)",
                       (pid, name or f"pid {pid}", int(priority), json.dumps(need), time.time(), group)).lastrowid
        _settle(c)
        state = c.execute("SELECT state FROM leases WHERE id=?", (id,)).fetchone()["state"]
        holders = [r["pid"] for r in c.execute("SELECT pid FROM leases WHERE state='held'")]
    lease_ = Lease(id, need, int(priority), name)
    start = time.time()
    try:
        while state != "held":
            if not wait or (timeout is not None and time.time() - start > timeout):
                release(id)
                return None
            left = None if timeout is None else max(0.0, timeout - (time.time() - start))
            _sleep_until_change(holders, left)
            with _tx() as c:
                _settle(c)
                row = c.execute("SELECT state FROM leases WHERE id=?", (id,)).fetchone()
                holders = [r["pid"] for r in c.execute("SELECT pid FROM leases WHERE state='held'")]
            state = row["state"] if row else "gone"
            if state == "gone":
                raise RuntimeError("the lease was removed while waiting")
    except BaseException:
        release(id)
        raise
    return lease_


lease = acquire  # reads better in a with-statement: `with mrm.lease(gpu=1): ...`


def release(id):
    with _tx() as c:
        c.execute("DELETE FROM leases WHERE id=?", (id,))
        _settle(c)
    _ring()


def reap():
    with _tx() as c:
        _settle(c)


def status():
    with _tx() as c:
        _settle(c)
        rows = [dict(r, resources=json.loads(r["resources"])) for r in c.execute("SELECT * FROM leases ORDER BY state, priority DESC, created")]
        cap = capacity(c)
    used = {}
    for r in rows:
        if r["state"] == "held":
            for k, v in r["resources"].items():
                used[k] = used.get(k, 0) + v
    return {"capacity": cap, "used": used, "leases": rows}
