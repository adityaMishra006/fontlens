"""Keeps the process small on hosts with little memory (FL_CPU_THREADS), and reports memory use."""
from __future__ import annotations

import os
import threading


def threads() -> int | None:
    v = os.environ.get("FL_CPU_THREADS", "").strip()
    return int(v) if v.isdigit() and int(v) > 0 else None


def limit_threads() -> None:
    """Native libraries start one worker thread per CPU of the host machine, each with its own
    buffers; on a shared host that can be dozens. Cap them when FL_CPU_THREADS is set."""
    n = threads()
    if not n:
        return
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, str(n))
    try:
        import cv2
        cv2.setNumThreads(n)
    except Exception:  # noqa: BLE001
        pass


def memory() -> dict:
    """Resident and peak memory in MB (Linux), with thread and CPU counts."""
    out = {"threads": threading.active_count(), "cpus": os.cpu_count()}
    try:
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                key, _, val = line.partition(":")
                if key in ("VmRSS", "VmHWM", "Threads"):
                    out[{"VmRSS": "rss_mb", "VmHWM": "peak_mb", "Threads": "os_threads"}[key]] = (
                        int(val.split()[0]) // 1024 if key != "Threads" else int(val))
    except OSError:
        pass
    return out
