"""Bounded host-side video queues and capture-volume headroom checks."""

from collections import deque
import ctypes
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time

MiB = 1024**2


def budget(count):
    total = 512 * MiB
    if os.name == "nt":
        # MEMORYSTATUSEX starts with two DWORDs, total physical and available physical.
        mem = (ctypes.c_uint64 * 8)()
        mem[0] = ctypes.sizeof(mem)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            total = min(2048 * MiB, mem[2] // 8)
    return min(128 * MiB, total // max(count, 1))


class Writer:
    """One producer, ordered data and timing writes. Never discard accepted frames on input failure."""

    def __init__(self, data, times, csv, capacity):
        self.data, self.times, self.csv = data, times, csv
        self.limit = capacity
        self.cv = threading.Condition()
        self.items = deque()
        self.pending = self.peak = self.written = 0
        self.failed = None
        self.done = False
        self.worker = (
            threading.Thread(target=self.drain, daemon=True) if capacity else None
        )

    def __enter__(self):
        if self.worker:
            self.worker.start()
        return self

    def __exit__(self, *_):
        if self.worker:
            with self.cv:
                self.done = True
                self.cv.notify_all()
            self.worker.join()
        if self.failed:
            raise self.failed
        for file in (self.data, self.times):
            file.flush()
            os.fsync(file.fileno())

    def put(self, data, row):
        if not self.worker:
            return self.write(data, row)
        with self.cv:
            self.cv.wait_for(
                lambda: (
                    self.failed
                    or not self.pending
                    or (
                        self.pending + len(data) <= self.limit
                        and len(self.items) < 4096
                    )
                )
            )
            if self.failed:
                raise self.failed
            self.items.append((data, row))
            self.pending += len(data)
            self.peak = max(self.peak, self.pending)
            self.cv.notify_all()

    def write(self, data, row):
        row[5] = self.data.tell()
        if self.data.write(data) != len(data):
            raise OSError("素材写入不完整")
        self.csv.writerow(row)
        self.written += len(data)
        if (row[0] + 1) % 20 == 0:
            self.data.flush()
            self.times.flush()

    def drain(self):
        try:
            while True:
                with self.cv:
                    self.cv.wait_for(lambda: self.done or self.items)
                    if not self.items:
                        return
                    data, row = self.items.popleft()
                self.write(data, row)
                with self.cv:
                    self.pending -= len(data)
                    self.cv.notify_all()
        except Exception as exc:
            with self.cv:
                self.failed = exc
                self.cv.notify_all()


def pressure(peers, free, incoming):
    reserve = 512 * MiB + incoming * 4
    for p in peers:
        w = getattr(p, "writer", None)
        # Leave space for the outstanding camera data, its MOV copy, and a
        # second copy of all accepted bytes during remux. Do not rely on OS cache speed.
        reserve += 2 * getattr(p, "capacity", 0)
        if w:
            if w.failed:
                return p.id + " 电脑写入失败"
            if w.limit and w.pending >= w.limit * 0.70:
                return p.id + " 电脑写入积压达到 70%"
            reserve += int(w.written * 1.03) + 2 * w.pending
    if free < reserve:
        return "保存盘剩余空间不足以继续录制并封装"
    return ""


def guard(master, folder, meta, peers):
    incoming = len(peers) * meta.get("kbps", 0) * 125
    while True:
        time.sleep(0.35)
        with master.lock:
            if master.phase != "recording" or master.meta is not meta:
                return
        try:
            reason = pressure(peers, shutil.disk_usage(folder).free, incoming)
        except OSError:
            reason = "无法查询保存盘"
        if reason:
            with master.lock:
                if master.phase != "recording" or master.meta is not meta:
                    return
                meta["disk_stop"] = reason
                master.error = reason + "，已请求整组停录"
                master.stop()
            return


def benchmark(folder, abort):
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < 768 * MiB:
        raise ValueError("测速需要至少 768 MiB 可用空间")
    blocks = [os.urandom(MiB) for _ in range(8)]
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".array-write-") as f:
        start = time.monotonic()
        for i in range(256):
            if abort.is_set():
                raise ValueError("已取消测速")
            f.write(blocks[i % len(blocks)])
        f.flush()
        os.fsync(f.fileno())
        return 256 * MiB / max(0.0001, time.monotonic() - start) / 1e6
