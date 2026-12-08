"""The whole manager: one SQLite file, no daemon, and it never starts or stops anyone's processes.

A lease is a row: who (a process id), what (amounts of named resources), a priority, and optionally a
group and a key. Waiting leases are granted by priority, then by the group served least recently, then by
age. A lease ends when it is released or when its process exits. Nothing is ever taken from a holder.

Memory is checked twice: against the ledger, and against what the machine really has free right now.
Nobody polls. A waiter sleeps in the kernel (kqueue) until a lease is released or a holder exits.
"""
import contextlib
import ctypes
import json
import os
import select
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

HOME = Path(os.environ.get("MRM_HOME", Path.home() / ".mrm"))
SETTINGS = {
    "reserve_ram_gb": 16.0,      # memory kept for the system; never leased
    "reserve_cpu": 2.0,          # cores kept for the system
    "reserve_disk_gb": 100.0,    # free disk that tool budgets may not eat into
    "backfill_minutes": 10.0,    # a smaller request may pass a blocked one until it has waited this long
    "thermal_gate": 2.0,         # grant nothing new at this macOS thermal level or above (0 nominal, 1 moderate, 2 heavy, 3+ critical)
    "auto_margin": 1.15,         # `auto` amounts are the past peak for the key times this
}


# ------------------------------------------------------------------ the machine

def _sysctl(name):
    return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True).stdout.strip()


def _ram_total_gb():
    try:
        return int(_sysctl("hw.memsize")) / 2**30
    except ValueError:
        return 16.0


def ram_free_gb():
    """Memory the system says is available right now."""
    if os.environ.get("MRM_FAKE_FREE_GB"):
        return float(os.environ["MRM_FAKE_FREE_GB"])
    try:
        return _ram_total_gb() * int(_sysctl("kern.memorystatus_level")) / 100
    except ValueError:
        return _ram_total_gb()


def thermal_level():
    """macOS thermal pressure: 0 nominal, 1 moderate, 2 heavy, 3 trapping, 4 sleeping."""
    if os.environ.get("MRM_FAKE_THERMAL"):
        return int(os.environ["MRM_FAKE_THERMAL"])
    try:
        out = subprocess.run(["notifyutil", "-g", "com.apple.system.thermalpressurelevel"], capture_output=True, text=True).stdout
        return int(out.split()[-1])
    except (ValueError, IndexError, OSError):
        return 0


class _Rusage(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in
                ("user", "system", "pkg_idle", "interrupt", "pageins", "wired", "resident", "footprint", "start", "exit")] + [("pad", ctypes.c_uint64 * 40)]


def _footprint_gb(pid):
    """Memory in use by a process and everything it started. 0 if it cannot be read."""
    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
    except OSError:
        return 0.0
    total, todo = 0, [pid]
    while todo:
        p = todo.pop()
        r = _Rusage()
        if lib.proc_pid_rusage(p, 0, ctypes.byref(r)) == 0:
            total += r.footprint
        todo += [int(x) for x in subprocess.run(["pgrep", "-P", str(p)], capture_output=True, text=True).stdout.split()]
    return total / 2**30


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


# ------------------------------------------------------------------ storage

def _db():
    HOME.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(HOME / "state.db", timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
        CREATE TABLE IF NOT EXISTS leases(id INTEGER PRIMARY KEY, pid INTEGER NOT NULL, name TEXT NOT NULL, priority INTEGER NOT NULL,
            resources TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL, granted REAL, grp TEXT, key TEXT, peak_ram_gb REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS served(grp TEXT PRIMARY KEY, at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, value REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS capacity(resource TEXT PRIMARY KEY, amount REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS budgets(owner TEXT NOT NULL, resource TEXT NOT NULL, amount REAL NOT NULL, PRIMARY KEY(owner, resource));
        CREATE TABLE IF NOT EXISTS history(key TEXT NOT NULL, at REAL NOT NULL, seconds REAL, asked TEXT, peak_ram_gb REAL);
        CREATE INDEX IF NOT EXISTS history_key ON history(key, at);""")
    have = {r["name"] for r in c.execute("PRAGMA table_info(leases)")}
    for col, kind in (("grp", "TEXT"), ("key", "TEXT"), ("peak_ram_gb", "REAL DEFAULT 0")):
        if col not in have:  # a ledger made by an older mrm
            c.execute(f"ALTER TABLE leases ADD COLUMN {col} {kind}")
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


def settings(c=None):
    own = c is None
    c = c or _db()
    try:
        s = dict(SETTINGS)
        s.update({r["name"]: r["value"] for r in c.execute("SELECT * FROM settings")})
        return s
    finally:
        if own:
            c.close()


def set_setting(name, value):
    if name not in SETTINGS:
        raise ValueError(f"no setting called '{name}'. Settings: {', '.join(SETTINGS)}")
    with _tx() as c:
        if value is None:
            c.execute("DELETE FROM settings WHERE name=?", (name,))
        else:
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (name, float(value)))
    _ring()


def capacity(c=None):
    """How much of each resource may be leased: the machine, minus what is kept for the system."""
    own = c is None
    c = c or _db()
    try:
        s = settings(c)
        cap = {"cpu": max(1.0, (os.cpu_count() or 1) - s["reserve_cpu"]), "gpu": 1.0,
               "ram_gb": float(max(1, round(_ram_total_gb() - s["reserve_ram_gb"]))), "net_mbps": 1000.0}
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


# ------------------------------------------------------------------ waking without polling

def _bell():
    return HOME / "changed"


def _ring():
    """Tell every waiter that something changed. Waiters sleep in the kernel on this file."""
    with open(_bell(), "a") as f:
        f.write(".")
    if _bell().stat().st_size > 4096:
        open(_bell(), "w").close()


def _sleep_until_change(pids, timeout):
    """Block until a lease changes or one of the holding processes exits."""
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


# ------------------------------------------------------------------ granting

def _finish(c, r):
    """Remove a lease and remember what it used, so the next request with the same key can be sized from it."""
    if r["key"] and r["state"] == "held":
        peak = max(r["peak_ram_gb"] or 0, _footprint_gb(r["pid"]) if _alive(r["pid"]) else 0)
        c.execute("INSERT INTO history VALUES(?,?,?,?,?)", (r["key"], time.time(), time.time() - (r["granted"] or time.time()), r["resources"], peak))
    c.execute("DELETE FROM leases WHERE id=?", (r["id"],))


def _settle(c):
    """Drop leases whose process is gone, then grant whatever now fits. Returns why granting is paused, if it is."""
    s = settings(c)
    rows = c.execute("SELECT * FROM leases").fetchall()
    live = []
    for r in rows:
        if _alive(r["pid"]):
            live.append(r)
        else:
            _finish(c, r)
    cap, used, untouched = capacity(c), {}, 0.0
    for r in live:
        if r["state"] != "held":
            continue
        need = json.loads(r["resources"])
        for k, v in need.items():
            used[k] = used.get(k, 0) + v
        if "ram_gb" in need:  # memory promised to this holder that it has not started using yet
            now = _footprint_gb(r["pid"])
            if now > (r["peak_ram_gb"] or 0):
                c.execute("UPDATE leases SET peak_ram_gb=? WHERE id=?", (now, r["id"]))
            untouched += max(0.0, need["ram_gb"] - now)
    waiting = [r for r in live if r["state"] == "waiting"]
    if not waiting:
        return None
    if thermal_level() >= s["thermal_gate"]:
        return "the machine is hot, so nothing new is being started until it cools"
    free_ram = ram_free_gb() - untouched
    served = {r["grp"]: r["at"] for r in c.execute("SELECT * FROM served")}
    # priority first; then the group that was served least recently; then whoever asked first
    waiting.sort(key=lambda r: (-r["priority"], served.get(r["grp"], 0.0) if r["grp"] else 0.0, r["created"], r["id"]))
    blocked, now = set(), time.time()  # resources that an earlier waiter has waited long enough to have first call on
    for r in waiting:
        need = json.loads(r["resources"])
        fits = all(used.get(k, 0) + v <= cap.get(k, 0) + 1e-9 for k, v in need.items()) and need.get("ram_gb", 0) <= free_ram + 1e-9
        if fits and not (blocked & set(need)):
            c.execute("UPDATE leases SET state='held', granted=? WHERE id=?", (now, r["id"]))
            for k, v in need.items():
                used[k] = used.get(k, 0) + v
            free_ram -= need.get("ram_gb", 0)
            if r["grp"]:
                c.execute("INSERT OR REPLACE INTO served VALUES(?,?)", (r["grp"], now))
                served[r["grp"]] = now
        elif now - r["created"] >= s["backfill_minutes"] * 60:
            blocked |= set(need)
    return None


def suggest(key, c=None):
    """Amounts to ask for under this key, from what earlier leases with the key really used. None if never seen."""
    own = c is None
    c = c or _db()
    try:
        rows = c.execute("SELECT peak_ram_gb FROM history WHERE key=? AND peak_ram_gb > 0 ORDER BY at DESC LIMIT 10", (key,)).fetchall()
        if not rows:
            return None
        return {"ram_gb": round(max(r["peak_ram_gb"] for r in rows) * settings(c)["auto_margin"], 1), "runs": len(rows)}
    finally:
        if own:
            c.close()


class Lease:
    def __init__(self, id, resources, priority, name):
        self.id, self.resources, self.priority, self.name = id, resources, priority, name

    def wanted_by(self):
        """Highest priority among leases waiting for something this one holds, or None.
        Lets a holder finish what it is doing and release when something more important is waiting."""
        with _tx() as c:
            _settle(c)
            rows = c.execute("SELECT priority, resources FROM leases WHERE state='waiting'").fetchall()
        p = [r["priority"] for r in rows if set(json.loads(r["resources"])) & set(self.resources)]
        return max(p) if p else None

    def measure(self):
        """Record how much memory the holder is using now. Call it while busy, so `auto` learns the real peak."""
        with _tx() as c:
            r = c.execute("SELECT pid, peak_ram_gb FROM leases WHERE id=?", (self.id,)).fetchone()
            if r:
                now = _footprint_gb(r["pid"])
                if now > (r["peak_ram_gb"] or 0):
                    c.execute("UPDATE leases SET peak_ram_gb=? WHERE id=?", (now, self.id))
                return now

    def release(self):
        release(self.id)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.release()


def acquire(resources=None, priority=0, name=None, pid=None, wait=True, timeout=None, group=None, key=None, **more):
    """Ask for resources, e.g. acquire(gpu=1, ram_gb=31). Blocks until granted and returns a Lease.

    ram_gb="auto" with a key sizes the request from what earlier leases with that key really used.
    The first time a key is seen there is nothing to go on, so pass a guess: ram_gb="auto:31".
    wait=False (or a timeout that runs out) returns None. A request larger than the machine raises ValueError."""
    asked = {**(resources or {}), **more}
    need = {}
    for k, v in asked.items():
        if isinstance(v, str) and v.startswith("auto"):
            if not key:
                raise ValueError("an `auto` amount needs a key, so mrm can look up what this job used before")
            past = suggest(key) if k == "ram_gb" else None
            guess = v.partition(":")[2]
            if past:
                v = min(past["ram_gb"], capacity().get(k, past["ram_gb"]))  # it ran here before, so it fits: never ask for more than the machine
            elif guess:
                v = float(guess)
            else:
                raise ValueError(f"nothing has run under the key '{key}' yet, so mrm cannot size {k}. Give a first guess: auto:AMOUNT")
        if v:
            need[k] = float(v)
    cap = capacity()
    for k, v in need.items():
        if k not in cap:
            raise ValueError(f"unknown resource '{k}'. Known: {', '.join(sorted(cap))}. Add one with: mrm capacity {k} AMOUNT")
        if v > cap[k]:
            raise ValueError(f"asked for {v:g} {k} but this machine offers {cap[k]:g}")
    pid = pid or os.getpid()
    with _tx() as c:
        id = c.execute("INSERT INTO leases(pid,name,priority,resources,state,created,grp,key) VALUES(?,?,?,?, 'waiting', ?,?,?)",
                       (pid, name or key or f"pid {pid}", int(priority), json.dumps(need), time.time(), group, key)).lastrowid
        why = _settle(c)
        state = c.execute("SELECT state FROM leases WHERE id=?", (id,)).fetchone()["state"]
        holders = [r["pid"] for r in c.execute("SELECT pid FROM leases WHERE state='held'")]
    start = time.time()
    try:
        while state != "held":
            left = None if timeout is None else timeout - (time.time() - start)
            if not wait or (left is not None and left <= 0):
                release(id)
                return None
            # memory freed by programs outside mrm, and cooling, ring no bell: look again after a while
            nap = 30.0 if why or "ram_gb" in need else None
            _sleep_until_change(holders, nap if left is None else min(left, nap or left))
            with _tx() as c:
                why = _settle(c)
                row = c.execute("SELECT state FROM leases WHERE id=?", (id,)).fetchone()
                holders = [r["pid"] for r in c.execute("SELECT pid FROM leases WHERE state='held'")]
            if row is None:
                raise RuntimeError("the lease was removed while waiting")
            state = row["state"]
    except BaseException:
        release(id)
        raise
    return Lease(id, need, int(priority), name)


lease = acquire  # reads better in a with-statement: `with mrm.lease(gpu=1): ...`


def release(id):
    with _tx() as c:
        r = c.execute("SELECT * FROM leases WHERE id=?", (id,)).fetchone()
        if r:
            _finish(c, r)
        _settle(c)
    _ring()


def budget(owner, resource=None, amount=None):
    """A tool's own cap on a resource it manages itself, registered so the caps can be seen and checked together.
    budget("mlr", "disk_gb", 100) registers; budget("mlr", "disk_gb", None) removes; budget() lists all."""
    with _tx() as c:
        if resource is not None:
            if amount is None:
                c.execute("DELETE FROM budgets WHERE owner=? AND resource=?", (owner, resource))
            else:
                others = c.execute("SELECT COALESCE(SUM(amount),0) s FROM budgets WHERE resource=? AND owner!=?", (resource, owner)).fetchone()["s"]
                if resource == "disk_gb":
                    room = shutil.disk_usage(Path.home()).total / 1e9 - settings(c)["reserve_disk_gb"]
                    if others + amount > room:
                        raise ValueError(f"{owner} asked for a {amount:g} GB disk budget, but other tools already hold {others:g} GB "
                                         f"of the {room:.0f} GB that budgets may use on this disk")
                c.execute("INSERT OR REPLACE INTO budgets VALUES(?,?,?)", (owner, resource, float(amount)))
        return [dict(r) for r in c.execute("SELECT * FROM budgets ORDER BY resource, owner")]


def status():
    with _tx() as c:
        why = _settle(c)
        rows = [dict(r, resources=json.loads(r["resources"])) for r in c.execute("SELECT * FROM leases ORDER BY state, priority DESC, created")]
        cap = capacity(c)
        budgets = [dict(r) for r in c.execute("SELECT * FROM budgets ORDER BY resource, owner")]
    used = {}
    for r in rows:
        if r["state"] == "held":
            for k, v in r["resources"].items():
                used[k] = used.get(k, 0) + v
    return {"capacity": cap, "used": used, "leases": rows, "budgets": budgets, "paused": why,
            "ram_free_gb": round(ram_free_gb(), 1), "thermal_level": thermal_level()}


def history(key=None, limit=20):
    c = _db()
    try:
        q = "SELECT * FROM history" + (" WHERE key=?" if key else "") + " ORDER BY at DESC LIMIT ?"
        return [dict(r, asked=json.loads(r["asked"])) for r in c.execute(q, ((key, limit) if key else (limit,)))]
    finally:
        c.close()
