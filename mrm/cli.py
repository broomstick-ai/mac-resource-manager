import argparse
import os
import signal
import subprocess
import sys
import time

from . import __version__, core


def _amount(s):
    s = s.strip().upper()
    for suffix in ("GB", "G"):
        if s.endswith(suffix):
            return float(s[: -len(suffix)])
    return float(s)


def _need(a):
    need = {}
    if a.gpu:
        need["gpu"] = 1
    if a.ram:
        need["ram_gb"] = _amount(a.ram)
    if a.cpu:
        need["cpu"] = _amount(a.cpu)
    if a.net:
        need["net_mbps"] = _amount(a.net)
    for item in a.res or []:
        k, _, v = item.partition("=")
        need[k] = _amount(v or "1")
    if not need:
        sys.exit("Say what you need, for example: --gpu --ram 31G")
    return need


def _add_need(p):
    p.add_argument("--gpu", action="store_true", help="the GPU (one program at a time)")
    p.add_argument("--ram", metavar="GB", help="memory, e.g. 31G")
    p.add_argument("--net", metavar="MBPS", help="download bandwidth in MB/s")
    p.add_argument("--res", action="append", metavar="NAME=AMOUNT", help="any other resource you defined with `mrm capacity`")
    p.add_argument("--priority", type=int, default=0, help="higher goes first (default 0)")
    p.add_argument("--group", help="among equal priorities, the group served least recently goes first")
    p.add_argument("--cpu", metavar="CORES", help="CPU cores")
    p.add_argument("--name", help="what to show in `mrm status`")


def _fmt(res):
    return ", ".join(f"{k} {v:g}" for k, v in res.items())


def cmd_status(a):
    s = core.status()
    print("resource      in use / total")
    for k, cap in sorted(s["capacity"].items()):
        print(f"  {k:<11} {s['used'].get(k, 0):g} / {cap:g}")
    held = [r for r in s["leases"] if r["state"] == "held"]
    waiting = [r for r in s["leases"] if r["state"] == "waiting"]
    print(f"\nrunning ({len(held)}):" if held else "\nnothing is running")
    for r in held:
        print(f"  {r['id']:>4}  prio {r['priority']:<3} {r['name']}  [{_fmt(r['resources'])}]  for {int(time.time() - r['granted'])}s  pid {r['pid']}")
    if waiting:
        print(f"\nwaiting ({len(waiting)}), next first:")
        for r in sorted(waiting, key=lambda r: (-r["priority"], r["created"])):
            print(f"  {r['id']:>4}  prio {r['priority']:<3} {r['name']}  [{_fmt(r['resources'])}]  for {int(time.time() - r['created'])}s  pid {r['pid']}")


def cmd_run(a):
    if not a.command:
        sys.exit("Give a command after --, for example: mrm run --gpu --ram 31G -- python train.py")
    need = _need(a)
    name = a.name or " ".join(a.command)[:60]
    try:
        lease = core.acquire(need, priority=a.priority, name=name, group=a.group)
    except ValueError as e:
        sys.exit(f"mrm: {e}")
    try:
        child = subprocess.Popen(a.command)
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda s, f: child.send_signal(s))
        code = child.wait()
    finally:
        lease.release()
    sys.exit(code)


def cmd_acquire(a):
    try:
        lease = core.acquire(_need(a), priority=a.priority, name=a.name, pid=a.pid or os.getppid(), wait=not a.no_wait, group=a.group)
    except ValueError as e:
        sys.exit(f"mrm: {e}")
    if lease is None:
        sys.exit(1)
    print(lease.id)


def cmd_release(a):
    core.release(a.id)


def cmd_capacity(a):
    if a.resource is None:
        for k, v in sorted(core.capacity().items()):
            print(f"{k} {v:g}")
        return
    if a.amount is None:
        sys.exit("Give an amount, or `default` to go back to the machine's own value.")
    core.set_capacity(a.resource, None if a.amount == "default" else _amount(a.amount))
    cmd_capacity(argparse.Namespace(resource=None))


def main(argv=None):
    p = argparse.ArgumentParser(prog="mrm", description="Share this Mac's GPU, memory, disk and network between programs, with leases.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")
    sub.add_parser("status", help="what is running, what is waiting, and what is free").set_defaults(fn=cmd_status)
    r = sub.add_parser("run", help="wait for resources, run a command, release when it exits: mrm run --gpu --ram 31G -- CMD")
    _add_need(r)
    r.add_argument("command", nargs=argparse.REMAINDER)
    r.set_defaults(fn=cmd_run)
    q = sub.add_parser("acquire", help="take a lease for the calling shell (or --pid) and print its id")
    _add_need(q)
    q.add_argument("--pid", type=int, help="the process that owns the lease (default: the caller); the lease ends when it dies")
    q.add_argument("--no-wait", action="store_true", help="fail at once instead of waiting")
    q.set_defaults(fn=cmd_acquire)
    x = sub.add_parser("release", help="give a lease back: mrm release ID")
    x.add_argument("id", type=int)
    x.set_defaults(fn=cmd_release)
    c = sub.add_parser("capacity", help="show or set how much of each resource there is: mrm capacity ram_gb 96")
    c.add_argument("resource", nargs="?")
    c.add_argument("amount", nargs="?")
    c.set_defaults(fn=cmd_capacity)
    a = p.parse_args(argv)
    if not a.cmd:
        return cmd_status(a)
    if getattr(a, "command", None) and a.command[0] == "--":
        a.command = a.command[1:]
    a.fn(a)


if __name__ == "__main__":
    main()
