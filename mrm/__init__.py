"""mrm: share one Mac's GPU, memory, CPU, disk and network between programs, with leases.

    import mrm
    with mrm.lease(gpu=1, ram_gb=31, priority=5, name="serve qwen4"):
        ...  # runs when the resources are free; released on exit, or if this process dies
"""
from .core import Lease, acquire, budget, capacity, history, lease, release, set_capacity, set_setting, settings, status, suggest

__all__ = ["Lease", "acquire", "lease", "release", "status", "capacity", "set_capacity", "budget", "suggest", "history", "settings", "set_setting"]
__version__ = "0.1.0"
