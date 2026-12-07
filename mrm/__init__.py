"""mrm: share one Mac's GPU, memory, disk and network between programs, with leases.

    import mrm
    with mrm.lease(gpu=1, ram_gb=31, priority=5, name="serve qwen4"):
        ...  # runs when the resources are free; released on exit, or if this process dies
"""
from .core import Lease, acquire, lease, status, capacity, set_capacity, release, reap

__all__ = ["Lease", "acquire", "lease", "status", "capacity", "set_capacity", "release", "reap"]
__version__ = "0.1.0"
