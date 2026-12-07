import argparse
import json
import sys
import time

from . import __version__, core

NO_ROOM = 75  # exit code when --no-wait or --timeout ends without a lease


def _amount(s):
    s = str(s).strip()
    if s.lower().startswith("auto"):
        head, _, guess = s.partition(":")
        return "auto" + (":" + str(_amount(guess)) if guess else "")
    u = s.upper()
    for suffix in ("GB", "G"):
        if u.endswith(suffix):
            return float(u[: -len(suffix)])
    return float(u)


def _need(a):
    need = {}
    if a.gpu:
        need["gpu"] = 1
    for flag, res in (("ram", "ram_gb"), ("cpu", "cpu"), ("net", "net_mbps")):
        if getattr(a, flag):
            need[res] = _amount(getattr(a, flag))
    for item in a.res or []:
        k, _, v = item.partition("=")
        need[k] = _amount(v or "1")
    if not need:
        sys.exit("Say what you need, for example: --gpu --ram 31G")
    return need


def _fmt(res):
    return ", ".join(f"{k} {v:g}" for k, v in res.items())


def cmd_status(a):
    s = core.status()
    if getattr(a, "json", False):
        return print(json.dumps(s, indent=1))
    print("resource      leased / total")
    for k, cap in sorted(s["capacity"].items()):
        print(f"  {k:<11} {s['used'].get(k, 0):g} / {cap:g}")
    print(f"  memory really free right now: {s['ram_free_gb']:g} GB")
    if s["paused"]:
        print(f"\nPAUSED: {s['paused']}")
    held = [r for r in s["leases"] if r["state"] == "held"]
    waiting = [r for r in s["leases"] if r["state"] == "waiting"]
    print(f"\nrunning ({len(held)}):" if held else "\nnothing holds a lease")
    for r in held:
        print(f"  {r['id']:>4}  prio {r['priority']:<3} {r['name']}  [{_fmt(r['resources'])}]  for {int(time.time() - r['granted'])}s  pid {r['pid']}")
    if waiting:
        print(f"\nwaiting ({len(waiting)}):")
        for r in sorted(waiting, key=lambda r: (-r["priority"], r["created"])):
            print(f"  {r['id']:>4}  prio {r['priority']:<3} {r['name']}  [{_fmt(r['resources'])}]  for {int(time.time() - r['created'])}s  pid {r['pid']}")
    if s["budgets"]:
        print("\nbudgets (caps each tool keeps for itself):")
        for b in s["budgets"]:
            print(f"  {b['owner']:<12} {b['resource']} {b['amount']:g}")


def cmd_acquire(a):
    try:
        lease = core.acquire(_need(a), priority=a.priority, name=a.name, pid=a.pid, wait=not a.no_wait,
                             timeout=a.timeout, group=a.group, key=a.key)
    except ValueError as e:
        sys.exit(f"mrm: {e}")
    if lease is None:
        print("mrm: no room right now. Run `mrm status` to see what holds it.", file=sys.stderr)
        sys.exit(NO_ROOM)
    print(lease.id)


def cmd_release(a):
    core.release(a.id)


def cmd_capacity(a):
    if a.resource and a.amount is None:
        sys.exit("Give an amount, or `default` to go back to the machine's own value.")
    if a.resource:
        core.set_capacity(a.resource, None if a.amount == "default" else _amount(a.amount))
    for k, v in sorted(core.capacity().items()):
        print(f"{k} {v:g}")


def cmd_budget(a):
    try:
        if a.owner and a.resource:
            core.budget(a.owner, a.resource, None if a.amount in (None, "none") else _amount(a.amount))
    except ValueError as e:
        sys.exit(f"mrm: {e}")
    for b in core.budget(None):
        print(f"{b['owner']:<12} {b['resource']} {b['amount']:g}")


def cmd_history(a):
    rows = core.history(a.key)
    if not rows:
        return print("nothing recorded yet" + (f" for '{a.key}'" if a.key else ""))
    for r in rows:
        print(f"{time.strftime('%m-%d %H:%M', time.localtime(r['at']))}  {r['key']:<40} asked [{_fmt(r['asked'])}]  "
              f"used {r['peak_ram_gb']:.1f} GB  ran {int(r['seconds'] or 0)}s")
    if a.key:
        s = core.suggest(a.key)
        if s:
            print(f"\n`--ram auto --key {a.key}` would ask for {s['ram_gb']:g} GB (from {s['runs']} runs).")


def cmd_set(a):
    try:
        if a.name:
            core.set_setting(a.name, None if a.value in (None, "default") else float(a.value))
    except ValueError as e:
        sys.exit(f"mrm: {e}")
    for k, v in core.settings().items():
        print(f"{k} {v:g}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="mrm", description="Leases on this Mac's GPU, memory, CPU, disk and network, so heavy programs take turns.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")
    s = sub.add_parser("status", help="what holds leases, what is waiting, what is free")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)
    q = sub.add_parser("acquire", help="wait for resources and print the lease id: mrm acquire --pid $$ --gpu --ram 31G")
    q.add_argument("--pid", type=int, required=True, help="the process the lease belongs to (in a shell: $$). The lease ends when it exits.")
    q.add_argument("--gpu", action="store_true", help="the GPU (one program at a time)")
    q.add_argument("--ram", metavar="GB", help="memory, e.g. 31G; `auto` sizes it from past runs with the same --key; `auto:31` gives a first guess")
    q.add_argument("--cpu", metavar="CORES")
    q.add_argument("--net", metavar="MBPS", help="download bandwidth in MB/s")
    q.add_argument("--res", action="append", metavar="NAME=AMOUNT", help="any resource you defined with `mrm capacity`")
    q.add_argument("--priority", type=int, default=0, help="higher goes first (default 0)")
    q.add_argument("--group", help="among equal priorities, the group served least recently goes first")
    q.add_argument("--key", help="a stable name for this kind of job; mrm remembers what jobs with the key really used")
    q.add_argument("--name", help="what to show in `mrm status`")
    q.add_argument("--no-wait", action="store_true", help=f"exit {NO_ROOM} at once instead of waiting")
    q.add_argument("--timeout", type=float, metavar="SECONDS", help=f"exit {NO_ROOM} if still waiting after this long")
    q.set_defaults(fn=cmd_acquire)
    x = sub.add_parser("release", help="give a lease back: mrm release ID")
    x.add_argument("id", type=int)
    x.set_defaults(fn=cmd_release)
    c = sub.add_parser("capacity", help="show or set how much of each resource may be leased: mrm capacity ram_gb 96")
    c.add_argument("resource", nargs="?")
    c.add_argument("amount", nargs="?")
    c.set_defaults(fn=cmd_capacity)
    b = sub.add_parser("budget", help="show or register a tool's own cap: mrm budget mlr disk_gb 100")
    b.add_argument("owner", nargs="?")
    b.add_argument("resource", nargs="?")
    b.add_argument("amount", nargs="?")
    b.set_defaults(fn=cmd_budget)
    h = sub.add_parser("history", help="what finished leases asked for and really used: mrm history [KEY]")
    h.add_argument("key", nargs="?")
    h.set_defaults(fn=cmd_history)
    t = sub.add_parser("set", help="show or change a setting: mrm set reserve_ram_gb 24")
    t.add_argument("name", nargs="?")
    t.add_argument("value", nargs="?")
    t.set_defaults(fn=cmd_set)
    a = p.parse_args(argv)
    (a.fn if a.cmd else cmd_status)(a)


if __name__ == "__main__":
    main()
