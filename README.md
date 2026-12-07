# mrm: mac-resource-manager

Programs on one Mac take turns on the GPU, memory, CPU and network.

A Mac has one GPU and one pool of memory. Start two local models at once and both crawl, or the machine swaps. `mrm` is a small ledger that fixes this: a program says what it needs, waits until that is free, runs, and gives it back.

It is one command, `mrm`, a small plugin for Claude Code, and one SQLite file. There is no background service.

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/broomstick-ai/mac-resource-manager/main/install.sh | sh
```

You need Python 3.9 or newer, which Macs already have. This installs once for the whole computer, into `~/.mrm`, and adds the Claude Code plugin if Claude Code is installed. Run it again to upgrade.

## Use

Put `mrm run` in front of anything heavy:

```sh
mrm run --gpu --ram 31G -- python serve_model.py
```

If the GPU and 31 GB are free, it starts now. If not, it waits its turn. When the command exits, or crashes, the lease is released and the next program starts.

```sh
mrm status
```

```
resource      in use / total
  cpu         0 / 18
  gpu         1 / 1
  net_mbps    0 / 1000
  ram_gb      31 / 112

running (1):
     1  prio 0   python serve_model.py  [gpu 1, ram_gb 31]  for 42s  pid 5120

waiting (1), next first:
     2  prio 0   python render.py  [gpu 1, ram_gb 20]  for 7s  pid 5177
```

## How it works

**Leases.** A lease is a promise of some amount of some resources to one process. It lasts until the process releases it or dies.

**Resources.** Four exist out of the box, sized from the machine. `gpu` is a single slot. `ram_gb` is the machine's memory minus room for the system. `cpu` is its cores. `net_mbps` is download bandwidth. You can add your own, for example `disk_gb`.

**The queue.** Waiting programs are served by priority, highest first, then by who asked first. A small request cannot jump ahead of a bigger one that is waiting for the same resource, so nothing waits forever.

**Groups.** Give related work a `--group` name, for example one per project. Among equal priorities, the group that was served least recently goes next, so one busy project cannot crowd out the others.

**No polling.** A waiting program sleeps until the system wakes it: when a lease is released, or when a program holding one exits or crashes.

**No pre-emption.** A running program is never interrupted. Priority only decides who is next. A program can ask whether something more important is waiting and choose to step aside.

**It is a ledger, not a guard.** `mrm` does not measure or throttle anything. It works because the heavy programs on the machine ask it first.

## Commands

| | |
|---|---|
| `mrm run --gpu --ram 31G -- CMD` | wait for the resources, run CMD, release when it exits |
| `mrm run --priority 5 --gpu -- CMD` | the same, ahead of lower priorities in the queue |
| `mrm status` | what is running, what is waiting, what is free |
| `mrm capacity` | how much of each resource there is |
| `mrm capacity ram_gb 96` | change an amount, or add a resource (`default` resets it) |
| `mrm acquire --gpu` then `mrm release ID` | take and return a lease by hand, from a shell script |

Options for `run` and `acquire`: `--gpu`, `--ram 31G`, `--cpu 8`, `--net 4`, `--res NAME=AMOUNT`, `--priority N`, `--group NAME`, `--name TEXT`.

## From Python

```python
import mrm

with mrm.lease(gpu=1, ram_gb=31, priority=5, name="benchmark"):
    run_benchmark()
```

A program that works through many small tasks can be polite between them:

```python
lease = mrm.acquire(gpu=1, ram_gb=31, priority=1)
for task in tasks:
    run(task)
    waiting = lease.wanted_by()          # highest priority waiting for what we hold, or None
    if waiting is not None and waiting > lease.priority:
        break
lease.release()
```

## Good to know

- Leases belong to a process. If it dies, the lease is gone and the next program is woken.
- A request for more than the machine has fails at once with a message.
- Everything lives in `~/.mrm`. Set `MRM_HOME` to move it.
- Mac only for now.
