"""Camera diagnostics, imaging controls and authenticated, sequential application updates."""

import hashlib
import hmac
import json
import os
import shutil
import socket
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import native
from .capture import check, cid

FIELDS = ["red", "green", "blue", "saturation", "contrast", "sharp", "nr", "gamma"]
DEFAULT = dict(zip(FIELDS, [0, 0, 0, -1, -1, 100, -1, 100]))


def command(bind, p, op):
    with native.connect(bind, p.addr, p.id, op) as f:
        return f.readline(512).decode("ascii").split()


def color(bind, p, values=None):
    op = "LOOK"
    if values is not None:
        v = [int(values[k]) for k in FIELDS]
        check(all(-1 <= x <= 4095 for x in v), "画质值越界")
        op = "COLOR " + " ".join(map(str, v))
    a = command(bind, p, op)
    check(len(a) == 15 and a[0] == "LOOK", p.id + " 未确认画质，检查参数和固件")
    x = list(map(int, a[1:]))
    return {
        "values": dict(zip(FIELDS, x)),
        "awake": bool(x[8]),
        "wb": x[9:12],
        "saturation": x[12],
        "contrast": x[13],
    }


def info(bind, p):
    a = command(bind, p, "INFO")
    check(len(a) == 13 and a[0] == "INFO", "未收到诊断")
    return dict(
        version=a[1],
        boot=a[2],
        **dict(
            zip(
                [
                    "uptime",
                    "available_kib",
                    "frames",
                    "utc",
                    "pts",
                    "rtt",
                    "hold",
                    "queued",
                    "retries",
                    "clock_age",
                ],
                map(int, a[3:]),
            )
        ),
    )


def log(s, event):
    with s.diag_lock:
        folder = s.data / "diagnostics"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "events.jsonl"
        if path.exists() and path.stat().st_size > 16 * 1024**2:
            path.replace(folder / "previous.jsonl")
        with path.open("a", encoding="utf8") as f:
            f.write(json.dumps({"at": time.time(), **event}, ensure_ascii=False) + "\n")


def watch(s):
    last = {}
    path = s.data / "diagnostics" / "events.jsonl"
    if path.is_file():
        try:
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - 256000))
                for row in f:
                    try:
                        event = json.loads(row)
                        if "boot" in event:
                            last[event["camera"]] = event["boot"]
                    except (ValueError, KeyError):
                        continue
        except OSError:
            pass
    kernels = {}
    prior = {}
    while not s.temperatures.done.wait(1):
        with s.lock:
            if not s.master or s.locator or s.maintenance:
                continue
            targets = [p for p in s.native_peers().values() if getattr(p, "pro", False)]
            bind = s.cfg.bind

        def sample(p, bind=bind):
            k = p.id
            try:
                a = info(bind, p)
                with s.lock:
                    temp = s.temperatures.get(k, p.addr)
                    a.update(
                        temperature=temp,
                        at=time.time(),
                        phase=s.master.phase if s.master else "off",
                    )
                    old = last.get(k)
                    if old and a["boot"] != old:
                        s.reboots[k] = {
                            "at": time.time(),
                            "previous": old,
                            "current": a["boot"],
                        }
                    last[k] = a["boot"]
                    s.diagnostics[k] = a
                    master = s.master
                if master:
                    master.monitor_stream(p, a["queued"])
                log(s, dict(camera=k, **a))
                if time.monotonic() - prior.get(k, 0) > (
                    0.8 if a["phase"] == "recording" else 5
                ):
                    prior[k] = time.monotonic()
                    with native.connect(bind, p.addr, k, "KLOG") as f:
                        data = f.read(8192)
                    if data and kernels.get(k) != hashlib.sha256(data).digest():
                        kernels[k] = hashlib.sha256(data).digest()
                        log(
                            s,
                            {
                                "camera": k,
                                "kernel": data.decode("utf8", "replace")[-3200:],
                            },
                        )
            except (OSError, ValueError, TypeError, KeyError) as e:
                try:
                    log(s, {"camera": k, "error": str(e)})
                except OSError:
                    pass

        if targets:
            with ThreadPoolExecutor(max_workers=min(12, len(targets))) as pool:
                list(pool.map(sample, targets))


def overview(s):
    path = Path(s.cfg.folder)
    while not path.exists() and path.parent != path:
        path = path.parent
    try:
        free = shutil.disk_usage(path).free
    except OSError:
        free = 0
    result = {
        "free": free,
        "health": s.diagnostics.copy(),
        "reboots": s.reboots.copy(),
        "job": s.advanced.copy(),
        "presets": list(s.presets),
        "sync": None,
    }
    m = s.master
    if not m:
        return result
    with m.lock:
        if m.phase not in ("recording", "draining", "packing") or not m.active:
            return result
        peers = list(m.active.values())
        tables = [getattr(p, "recent", {}).copy() for p in peers]
        common = sorted(set.intersection(*(set(t) for t in tables)))
        if not common:
            return result
        spans = []
        bounds = []
        held = 0
        gaps = 0
        fps = m.meta["fps"]
        for i in common:
            vals = [t[i] for t in tables]
            spans.append(max(x[0] for x in vals) - min(x[0] for x in vals))
            bounds.append(
                max(x[0] + (x[1] + 1) // 2 for x in vals)
                - min(x[0] - (x[1] + 1) // 2 for x in vals)
            )
            held += sum(bool(x[2]) for x in vals)
            gaps += sum(
                not 500000 < (t[i][3] - t[i - 1][3]) * fps < 1500000
                for t in tables
                if i - 1 in t
            )
        result["sync"] = {
            "frame": common[-1],
            "rows": len(common),
            "median": statistics.median(spans),
            "p95": sorted(spans)[(95 * len(spans) - 1) // 100],
            "maximum": max(spans),
            "margin": max(bounds),
            "held": held,
            "gaps": gaps,
            "drift": spans[-1] - spans[0],
            "pc_pending": sum(
                p.writer.pending for p in peers if getattr(p, "writer", None)
            ),
            "pc_limit": sum(
                p.writer.limit for p in peers if getattr(p, "writer", None)
            ),
            "retries": sum(p.link.retries for p in peers if p.link),
        }
    return result


def key_path(cam):
    return (
        Path(os.environ.get("LOCALAPPDATA", Path.home()))
        / "ArrayCapture"
        / "keys"
        / (cid(cam) + ".key")
    )


def update_request(bind, p, op, data=b"", digest=None):
    key = key_path(p.id).read_bytes()
    check(len(key) == 32, "本机配对密钥无效")
    h = digest or hashlib.sha256(data).hexdigest()
    with (
        socket.create_connection(
            (p.addr, native.PORT), timeout=8, source_address=(bind, 0)
        ) as sock,
        sock.makefile("rb") as f,
    ):
        sock.sendall(f"UPDATE {p.id}\n".encode())
        a = f.readline(128).decode().split()
        check(
            len(a) == 2 and a[0] == "CHALLENGE" and len(a[1]) == 64,
            "请先关闭预览，等待相机待机并检查配对",
        )
        cmd = f"{op} {len(data)} {h}"
        sig = hmac.new(key, f"AC9 {p.id} {a[1]} {cmd}".encode(), "sha256").hexdigest()
        sock.sendall(f"{cmd} {sig}\n".encode())
        line = f.readline(180).decode().split()
        if op == "BACKUP":
            check(
                len(line) == 3
                and line[0] == "IMAGE"
                and 4096 <= int(line[1]) <= 3145728,
                "未获取旧程序",
            )
            image = f.read(int(line[1]))
            check(
                len(image) == int(line[1])
                and hashlib.sha256(image).hexdigest() == line[2],
                "备份校验失败",
            )
            return image
        if op == "INSTALL":
            check(line == ["SEND"], "未通过配对、容量或状态检查")
            sock.sendall(data)
            check(f.readline(64) == b"RESTART\n", "未确认安装，等待自动回退后核对版本")
        else:
            check(line == ["OK"], "未确认新版本")


def upgrade(s, peers, path, digest):
    path = Path(path)
    check(
        path.is_file() and 4096 <= path.stat().st_size <= 3145728,
        "请选择本板专用 ARM 应用文件",
    )
    data = path.read_bytes()
    h = hashlib.sha256(data).hexdigest()
    check(
        h == digest.lower()
        and data[:6] == b"\x7fELF\x01\x01"
        and data[18:20] == b"\x28\x00",
        "文件校验或架构错误",
    )
    bind = s.cfg.bind
    for p in peers:
        check(
            len(key_path(p.id).read_bytes()) == 32
            and native.exposure(bind, p.addr, p.id)["sleeping"],
            "需要全部配对且待机",
        )
    for p in peers:
        if s.abort.is_set():
            raise ValueError("已停止后续升级")
        s.advanced["status"] = "备份并升级 " + p.id
        with s.lock:
            check(
                s.master.phase == "idle" and s.native_peers().get(p.id) is p,
                "机位已变化",
            )
        check(native.exposure(bind, p.addr, p.id)["sleeping"], "请先停止预览")
        old = update_request(bind, p, "BACKUP")
        folder = s.data / "rollback" / p.id
        folder.mkdir(exist_ok=True, parents=True)
        backup = folder / (hashlib.sha256(old).hexdigest() + ".bin")
        if not backup.exists():
            backup.write_bytes(old)
        check(backup.read_bytes() == old, "旧程序落盘校验失败")
        log(s, {"camera": p.id, "install": h, "previous": backup.stem})
        update_request(bind, p, "INSTALL", data)
        end = time.monotonic() + 55
        reason = "等待重新接入"
        while time.monotonic() < end:
            time.sleep(1)
            try:
                with s.lock:
                    q = s.native_peers().get(p.id)
                if not q or q is p or q.addr != p.addr:
                    continue
                info(bind, q)
                check(native.exposure(bind, q.addr, q.id)["sleeping"], "设备未待机")
                check(update_request(bind, q, "BACKUP") == data, "安装后哈希不符")
                update_request(bind, q, "CONFIRM", digest=h)
                log(s, {"camera": p.id, "confirmed": h})
                break
            except (OSError, ValueError) as e:
                reason = str(e)
        else:
            raise ValueError(p.id + " 未确认，停止后续升级。等待回退并核对 " + reason)
    return f"已逐台备份并核对 {len(peers)} 台应用"
