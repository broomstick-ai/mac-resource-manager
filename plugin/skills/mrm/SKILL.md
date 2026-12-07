---
name: mrm
description: Take turns on this Mac's GPU, memory, CPU and network with leases (the `mrm` command). Use it before starting anything heavy on this machine - a local model, a training or rendering job, a large build, a big download - and when the user asks what is using the GPU or memory, or why a job is waiting.
---

# mrm: leases on this Mac's resources

`mrm` is a command you run in Bash. A program asks it for what it needs, waits its turn, and gives it back when it finishes. It is only a ledger: it never starts, stops or limits a process, so it works only if heavy jobs ask it first.

## Before something heavy

In one Bash command, take the lease, run the job, release:

```
id=$(mrm acquire --pid $$ --gpu --ram 31G --name "serve qwen4") && { python serve.py; mrm release $id; }
```

- `--pid $$` ties the lease to that shell. If it dies, the lease ends by itself.
- `--gpu` is one program at a time. `--ram` is in GB and includes GPU memory. `--cpu` is cores. `--net` is download MB/s.
- `--priority N`: higher goes first among those waiting. Nothing is taken from a job that is running.
- `--group NAME` (use the project's name): among equal priorities, the group served least recently goes next.
- Waiting costs nothing; `acquire` sleeps until woken. Run a long job in the background and wait for it to finish. Never loop on `mrm status` to see whether it is your turn.
- `--no-wait` or `--timeout SECONDS` exit with code 75 when there is no room.
- A request bigger than the machine fails at once. Do not retry it; make it smaller.

## Not sure how much memory?

Give the job a stable `--key` and let mrm learn:

```
mrm acquire --pid $$ --key train-small --ram auto:40     # 40 GB is the guess for the first run only
mrm history train-small                                  # what past runs really used
```

After the first run, `auto` asks for the measured peak plus a margin. Use the same key for the same kind of job.

## Looking

```
mrm status        # leases, the queue, what is free, and whether granting is paused for heat
mrm status --json
```

When the user asks why something is slow or stuck, run `mrm status` first.

## From Python

```python
import mrm
with mrm.lease(gpu=1, ram_gb=31, priority=5, name="benchmark"):
    ...
```

A program that runs many small tasks should check `lease.wanted_by()` between tasks and release if a higher priority is waiting.

## Only when the user asks

```
mrm capacity ram_gb 96          # offer less memory to leases
mrm budget mytool disk_gb 50    # register a tool's own disk cap
mrm set reserve_ram_gb 24       # keep more memory for the system
```
