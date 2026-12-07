# mrm: mac-resource-manager

Heavy programs on one Mac take turns on the GPU, memory, CPU and network.

A Mac has one GPU and one pool of memory. Start two local models at once and both crawl, or the machine starts swapping. `mrm` is a small ledger that fixes this: a program says what it needs, waits until that is free, does its work, and gives it back.

It is one command, `mrm`, a small plugin for Claude Code, and one SQLite file. There is no background service, and `mrm` never starts, stops or touches anyone's processes. It only keeps the ledger.

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/broomstick-ai/mac-resource-manager/main/install.sh | sh
```

You need Python 3.9 or newer, which Macs already have. This installs once for the whole computer, into `~/.mrm`, and adds the Claude Code plugin if Claude Code is installed. Run it again to upgrade.

## Use

From Python, wrap the heavy part:

```python
import mrm

with mrm.lease(gpu=1, ram_gb=31, name="serve qwen4"):
    serve_the_model()
```

If the GPU and 31 GB are free, it runs now. If not, it waits its turn. When the block ends, or the program crashes, the lease is gone and the next program is woken.

From a shell script:

```sh
id=$(mrm acquire --pid $$ --gpu --ram 31G) || exit
python serve_model.py
mrm release $id
```

The lease belongs to the process you name with `--pid` (`$$` is your script). If the script dies before `release`, the lease ends with it.

```sh
mrm status
```

```
resource      leased / total
  cpu         0 / 16
  gpu         1 / 1
  net_mbps    0 / 1000
  ram_gb      31 / 112
  memory really free right now: 84.2 GB

running (1):
     1  prio 0   serve qwen4  [gpu 1, ram_gb 31]  for 42s  pid 5120

waiting (1):
     2  prio 0   render  [gpu 1, ram_gb 20]  for 7s  pid 5177
```

## How it works

**Leases.** A lease is a promise of some amount of some resources to one process. It lasts until the process releases it or exits.

**Resources.** Four exist out of the box, sized from the machine: `gpu` (one slot), `ram_gb`, `cpu` (cores) and `net_mbps` (download bandwidth). 16 GB of memory and 2 cores are kept back for the system and never leased. You can add your own resources. Memory used by the GPU is ordinary memory on a Mac, so ask for it as `ram_gb`.

**Memory is checked twice.** A request must fit the ledger, and it must fit the memory that is really free right now, minus what earlier leases were promised and have not used yet. The second check covers programs that never asked `mrm` for anything.

**The queue.** Highest priority first. Among equal priorities, the group served least recently goes next, then whoever asked first. A small request may slip past a big one that is stuck, until the big one has waited 10 minutes; after that it has first call.

**No pre-emption.** A holder is never interrupted. Priority only decides who is next. A holder can ask whether something more important is waiting and choose to step aside.

**No polling.** A waiting program sleeps until the system wakes it: when a lease is released, or when a program holding one exits or crashes.

**Heat.** While macOS reports heavy thermal pressure, nothing new is granted. Holders keep running.

**Learning sizes.** Give a lease a `key`, a stable name for that kind of job. `mrm` records how much memory jobs with that key really used. Next time, ask for `auto` and it sizes the request from the record.

**Budgets.** A tool that manages its own disk space registers its cap, for example `mrm budget mlr disk_gb 100`. `mrm` shows the caps together and refuses one that would overbook the disk. Each tool still does its own cleaning up.

**It is a ledger, not a guard.** macOS cannot fence a program's memory or cores, so `mrm` does not pretend to. It works because the heavy programs on the machine ask it first.

## Commands

| | |
|---|---|
| `mrm status` | what holds leases, what is waiting, what is free (`--json` for programs) |
| `mrm acquire --pid $$ --gpu --ram 31G` | wait for the resources, print the lease id |
| `mrm release ID` | give a lease back |
| `mrm acquire … --no-wait` or `--timeout 600` | exit with code 75 instead of waiting (forever) |
| `mrm acquire … --key train --ram auto:40` | size memory from past runs of `train`; 40 GB is the guess for the first run |
| `mrm history [KEY]` | what finished leases asked for and really used |
| `mrm capacity [RESOURCE AMOUNT]` | show, change or add a resource (`default` resets it) |
| `mrm budget [TOOL RESOURCE AMOUNT]` | show or register a tool's own cap |
| `mrm set [NAME VALUE]` | settings: system reserve, backfill time, thermal gate |

Options for `acquire`: `--gpu`, `--ram 31G`, `--cpu 8`, `--net 4`, `--res NAME=AMOUNT`, `--priority N`, `--group NAME`, `--key NAME`, `--name TEXT`.

## From Python

```python
import mrm

lease = mrm.acquire(gpu=1, ram_gb="auto:31", key="bench:qwen4", priority=1, group="my-project")
for task in tasks:
    run(task)
    waiting = lease.wanted_by()          # highest priority waiting for what we hold, or None
    if waiting is not None and waiting > lease.priority:
        break                            # step aside between tasks
lease.release()
```

`mrm.acquire(..., wait=False)` and `timeout=SECONDS` return `None` when there is no room. `lease.measure()` records the holder's memory use at that moment; call it while busy so `auto` learns the real peak. `mrm.status()`, `mrm.suggest(key)` and `mrm.budget(tool, resource, amount)` match the commands.

## Good to know

- Leases belong to a process. If it dies, the lease is gone and the next program is woken.
- A request for more than the machine offers fails at once with a message.
- Everything lives in `~/.mrm`. Set `MRM_HOME` to move it.
- Mac only.
