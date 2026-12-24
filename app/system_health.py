"""Public, read-only Linux system health metrics."""

import os
import shutil
import subprocess
import time
from pathlib import Path


def safe_read(filename):
    try:
        return Path(filename).read_text().strip()
    except OSError:
        return None


def cpu_times():
    text = safe_read("/proc/stat")
    if not text:
        return None
    try:
        values = list(map(int, text.splitlines()[0].split()[1:9]))
        return sum(values), values[3] + values[4]
    except (ValueError, IndexError):
        return None


def cpu_usage():
    first = cpu_times()
    if first is None:
        return None
    time.sleep(0.25)
    second = cpu_times()
    if second is None:
        return None
    total = second[0] - first[0]
    idle = second[1] - first[1]
    if total <= 0 or not 0 <= idle <= total:
        return None
    return round(100 * (total - idle) / total, 1)


def memory():
    text = safe_read("/proc/meminfo")
    if not text:
        return None
    try:
        values = {}
        for line in text.splitlines():
            key, value = line.split(":", 1)
            if key in ("MemTotal", "MemAvailable"):
                values[key] = int(value.split()[0]) * 1024
        total = values["MemTotal"]
        available = values["MemAvailable"]
        if total <= 0 or not 0 <= available <= total:
            return None
        return dict(
            total_bytes=total,
            available_bytes=available,
            used_bytes=total-available,
            percent=round(100*(total-available)/total, 1),
        )
    except (ValueError, KeyError, IndexError):
        return None


def temperature():
    value = safe_read("/sys/class/thermal/thermal_zone0/temp")
    try:
        result = int(value) / 1000
        return round(result, 1) if -20 <= result <= 150 else None
    except (TypeError, ValueError):
        return None


def uptime():
    try:
        return int(float(safe_read("/proc/uptime").split()[0]))
    except (AttributeError, ValueError, IndexError, OverflowError):
        return None


def power_status():
    command = shutil.which("vcgencmd")
    if not command:
        return None
    try:
        result = subprocess.run(
            [command, "get_throttled"],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        )
        flags = int(result.stdout.strip().split("=")[1], 16)
        return dict(
            undervoltage=bool(flags & 1),
            frequency_capped=bool(flags & 2),
            throttled=bool(flags & 4),
            thermal_limit=bool(flags & 8),
            historical_undervoltage=bool(flags & (1 << 16)),
            historical_throttling=bool(flags & (1 << 18)),
        )
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def storage():
    devices = set()
    disks = []

    def add(directory, label):
        try:
            device = os.stat(directory).st_dev
            if device in devices:
                return
            usage = shutil.disk_usage(directory)
            if usage.total <= 0:
                return
            devices.add(device)
            disks.append(dict(
                label=label,
                total_bytes=usage.total,
                used_bytes=usage.used,
                available_bytes=usage.free,
                percent=round(100*(1-usage.free/usage.total), 1),
            ))
        except OSError:
            pass

    add("/", "System storage")
    add("/var/lib/ground-station", "Station storage")

    mounts = safe_read("/proc/self/mounts") or ""
    external = 0

    for line in mounts.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        source, mount, filesystem = fields[:3]
        if not source.startswith("/dev/"):
            continue
        if not mount.startswith(("/mnt/", "/media/", "/run/media/")):
            continue
        mount = mount.replace(chr(92)+"040", " ")
        previous = len(disks)
        add(mount, f"Additional storage {external+1}")
        if len(disks) > previous:
            external += 1

    return disks


def snapshot():
    try:
        load = [round(v, 2) for v in os.getloadavg()]
    except OSError:
        load = None

    return dict(
        measured_at=int(time.time()),
        cpu_percent=cpu_usage(),
        cpu_cores=os.cpu_count(),
        cpu_temperature_c=temperature(),
        memory=memory(),
        storage=storage(),
        uptime_seconds=uptime(),
        load_average=load,
        power=power_status(),
    )
