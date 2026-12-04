"""Local console jobs. Serialize operations against capture and maintenance."""

import json
import threading
import time

from pydantic import BaseModel, Field

from . import equipment as eq
from . import native, series, storage
from .capture import check, save_json


class Request(BaseModel):
    op: str
    ids: list[str] = Field(default_factory=list, max_length=64)
    values: dict[str, int] = Field(default_factory=dict)
    reference: str = ""
    name: str = Field(default="", max_length=60)
    total: int = Field(default=4, ge=2, le=8)
    pre: int = Field(default=1, ge=0, le=7)
    us: int = Field(default=8000, ge=100, le=39840)
    iso: int = Field(default=400, ge=100, le=6400)
    step: float = Field(default=1, ge=0.25, le=2)
    count: int = Field(default=3, ge=1, le=10000)
    interval: float = Field(default=10, ge=5, le=86400)
    first: float = Field(default=0, ge=0)
    mode: str = "R"
    groups: list[str] = Field(default_factory=list, max_length=200)
    mm: float = Field(default=30, gt=0, le=500)
    stride: int = Field(default=1, ge=1, le=100000)
    frame: int = Field(default=0, ge=0)
    limit: int = Field(default=1, ge=0, le=100000)
    calibrated: bool = True
    path: str = ""
    digest: str = ""


def init(s):
    s.diag_lock = threading.Lock()
    s.diagnostics = {}
    s.reboots = {}
    s.advanced = {}
    s.maintenance = False
    s.abort = threading.Event()
    s.fire = threading.Event()
    file = s.data / "presets.json"
    s.presets = json.loads(file.read_text("utf8")) if file.exists() else {}
    s.watch_started = False


def monitor(s):
    if not s.watch_started:
        s.watch_started = True
        threading.Thread(target=eq.watch, args=(s,), daemon=True).start()


def calibration_path(s, kind):
    return s.data / "calibration" / (kind + ".json")


def execute(s, r):
    with s.lock:
        if r.op == "fire":
            check(
                s.advanced.get("ready") and s.master and s.master.phase == "ready",
                "未完成预拍预备",
            )
            if not s.fire.is_set():
                s.trigger_us = s.master.clock.now()
            s.fire.set()
            return
        if r.op == "cancel":
            check(s.advanced.get("running"), "没有扩展任务")
            s.abort.set()
            return
        s.idle()
        check(
            r.op
            in (
                "read",
                "set",
                "lock",
                "save",
                "restore",
                "burst",
                "hdr",
                "schedule",
                "calibrate",
                "dataset",
                "upgrade",
                "disk",
            ),
            "未知操作",
        )
        local = r.op in ("calibrate", "dataset", "disk")
        peers = s.native_peers() if not local else {}
        if not local:
            check(
                r.ids
                and len(set(r.ids)) == len(r.ids)
                and all(k in peers and peers[k].pro for k in r.ids),
                "请选择在线 0.9 机位",
            )
        selected = [peers[k] for k in r.ids] if not local else []
        s.abort.clear()
        s.fire.clear()
        s.advanced = {
            "running": True,
            "status": "正在准备",
            "op": r.op,
            "colors": s.advanced.get("colors", {}),
        }
        s.maintenance = r.op == "upgrade"

        def job():
            result = ""
            try:
                result = work(s, r, selected)
                return result
            except Exception as e:
                result = "未完成 · " + str(e)
                raise
            finally:
                with s.lock:
                    if (
                        r.op in ("burst", "hdr", "schedule")
                        and s.master
                        and (
                            r.op == "burst"
                            or s.master.phase not in ("idle", "packing", "draining")
                        )
                    ):
                        s.master.reset()
                    s.maintenance = False
                    s.advanced.update(status=result, running=False, ready=False)
                try:
                    eq.log(s, {"operation": r.op, "result": result})
                except OSError:
                    pass

        s.launch("专业工具运行中", job)


def work(s, r, peers):
    if r.op == "disk":
        rate = storage.benchmark(s.cfg.folder, s.abort)
        return f"保存目录 {s.cfg.folder} · 256 MiB 短测 {rate:.1f} MB/s（含刷盘）。缓存可能提高短测结果，长录请留余量。"

    bind = s.cfg.bind
    if r.op == "upgrade":
        return eq.upgrade(s, peers, r.path, r.digest)
    if r.op == "burst":
        check(r.pre < r.total, "预拍张数必须小于总张数")
        return series.burst(s, r.ids, r.total, r.pre)
    if r.op == "hdr":
        check(r.count in (3, 5), "请选择三档或五档")
        return series.bracket(s, r.ids, r.us, r.iso, r.step, r.count)
    if r.op == "schedule":
        return series.schedule(s, r.ids, r.mode, r.count, r.interval, r.first)
    if r.op in ("calibrate", "dataset"):
        from . import vision

        groups = [s.group(k) for k in dict.fromkeys(r.groups)]
        check(groups, "请选择拍摄组")
        path = calibration_path(s, vision.family(groups[0][1]))
        if r.op == "calibrate":
            cal = vision.calibrate(groups, r.mm, path)
            return (
                "已保存标定 · "
                + ", ".join(
                    f"{k} RMS {v['rms']:.3f} px" for k, v in cal["cameras"].items()
                )
                + " · "
                + str(path)
            )
        check(len(groups) == 1, "一次导出一个拍摄组")
        check(
            not r.calibrated or path.exists(),
            "该视野未标定，可取消使用标定并仅导出图像",
        )
        cal = json.loads(path.read_text("utf8")) if r.calibrated else None
        return "已导出 " + str(
            vision.dataset(*groups[0], cal, r.stride, r.frame, r.limit, s.abort)
        )
    ref = None
    if r.op == "lock":
        p = next((p for p in peers if p.id == r.reference), peers[0])
        native.preview(bind, p.addr, p.id)
        time.sleep(0.9)
        ref = eq.color(bind, p)["wb"]
        check(all(64 <= x <= 4095 for x in ref), "等待参考机白平衡稳定后再试")
    if r.op == "save":
        check(r.name.strip() and r.name not in s.presets, "请使用新的非空预设名")
    if r.op == "restore":
        check(
            r.name in s.presets and all(p.id in s.presets[r.name] for p in peers),
            "预设未覆盖所选机位",
        )
    snapshot = {}
    errors = []
    for p in peers:
        try:
            if s.abort.is_set():
                raise ValueError("已取消")
            values = None
            if r.op == "set":
                values = r.values
            if ref:
                values = dict(
                    eq.color(bind, p)["values"], **dict(zip(eq.FIELDS[:3], ref))
                )
            if r.op == "restore":
                a = s.presets[r.name][p.id]
                values = a["values"]
                native.exposure(bind, p.addr, p.id, (a["us"], a["iso"]))
            result = eq.color(bind, p, values)
            with s.lock:
                s.advanced["colors"][p.id] = result
            if r.op == "save":
                e = native.exposure(bind, p.addr, p.id)
                snapshot[p.id] = {
                    "values": result["values"],
                    "us": e["us"],
                    "iso": e["iso"],
                }
        except (KeyError, OSError, ValueError) as e:
            errors.append(p.id + " " + str(e))
    check(not errors, "部分机位可能已生效 · " + " / ".join(errors))
    if r.op == "save":
        with s.lock:
            s.presets[r.name] = snapshot
            s.data.mkdir(parents=True, exist_ok=True)
            save_json(s.data / "presets.json", s.presets)
    return f"已确认 {len(peers)} 台"
