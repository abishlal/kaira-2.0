"""System stats. Inside Docker Desktop these describe the Docker VM, not Windows itself."""

import time

import psutil

_boot = psutil.boot_time()
psutil.cpu_percent(None)  # prime the counter


def snapshot() -> dict:
    vm = psutil.virtual_memory()
    du = psutil.disk_usage("/")
    return {
        "cpu": psutil.cpu_percent(None),
        "cores": psutil.cpu_count(),
        "mem_used_gb": round(vm.used / 1e9, 1),
        "mem_total_gb": round(vm.total / 1e9, 1),
        "mem_pct": vm.percent,
        "disk_pct": du.percent,
        "uptime_h": round((time.time() - _boot) / 3600, 1),
    }
