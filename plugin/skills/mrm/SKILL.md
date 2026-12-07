---
name: mrm
description: Take turns on this Mac's GPU, memory, CPU and network with leases (the `mrm` command). Use it before starting anything heavy on this machine - a local model, a training or rendering job, a large build, a big download - and when the user asks what is using the GPU or memory, or why a job is waiting.
---

# mrm: leases on this Mac's resources

`mrm` is a command you run in Bash. Programs ask it for what they need, wait their turn, and give it back when they finish. It keeps a ledger; it does not measure or limit anything by force, so it only works if heavy jobs go through it.

## Starting something heavy

Wrap the command. It waits until the resources are free, runs, and releases when the command exits or dies:

```
mrm run --gpu --ram 31G --name "serve qwen4" -- python serve.py
mrm run --net 4 -- curl -LO https://example.com/big-file
mrm run --gpu --priority 5 -- ./urgent-job        # higher priority goes first among those waiting
```

- `--gpu` is one program at a time. `--ram` is in GB. `--cpu` is cores. `--net` is download MB/s.
- `--group NAME` (for example the project's name) makes projects take turns: among equal priorities the group served least recently goes next.
- Waiting costs nothing: the command sleeps until it is woken. Run it in the background and wait for it to finish; never loop on `mrm status` to see if it is your turn.
- Ask for what the job really needs. If you do not know the memory, estimate from the model's size on disk plus a few GB.
- Nothing is taken away from a job that is running. Priority only orders the queue.
- A request bigger than the machine fails at once with a message; do not retry it, make it smaller.

For a long background job, run the same command in the background. Do not start heavy work outside `mrm` to skip the queue.

## Looking

```
mrm status        # what is running, what is waiting (next first), what is free
mrm capacity      # how much of each resource this machine has
```

When the user asks why something is slow or stuck, run `mrm status` first.

## From Python

```python
import mrm
with mrm.lease(gpu=1, ram_gb=31, priority=5, name="benchmark"):
    ...
```

`lease.wanted_by()` returns the highest priority waiting for what you hold, or None. A program that runs many small tasks should check it between tasks and release if something more important is waiting.

## Changing what the machine offers

Only when the user asks:

```
mrm capacity ram_gb 96          # offer less memory to leases
mrm capacity disk_gb 350        # define a new resource
mrm capacity ram_gb default     # back to the machine's own value
```
