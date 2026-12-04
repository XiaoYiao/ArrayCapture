"""Shared Action Console adapter for SNAP and ArrayCapture. No network I/O on import."""

import asyncio
import hashlib
import json
import os
import struct
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from . import capture, equipment, native, snap, studio, thermal
from .capture import check, cid, component, save_json
from .export_frames import export
from .locator import Locator

DATA = (
    Path(os.environ.get("ACTION_CONSOLE_DATA", capture.BASE / "data")).resolve()
    / "cv610"
)
router = APIRouter(prefix="/api/v2/cv610")


class Settings(BaseModel):
    bind: str
    targets: list[str] = Field(max_length=64)
    folder: str
    project: str
    port: int = Field(default=9860, ge=1024, le=65535)
    upload_port: int = Field(default=9761, ge=1024, le=65535)
    profile: Literal["4k20", "4k25", "4k26avc", "4k26hevc", "1440p60", "1080p60"] = (
        "4k20"
    )
    gop: int = Field(default=1, ge=1, le=4)
    rate: int = Field(default=40, ge=4, le=80)
    beacon: bool = True
    transfer: Literal["stream", "store"] = "stream"
    keep: bool = False
    aliases: dict[str, str] = Field(default_factory=dict, max_length=256)


class Locate(BaseModel):
    action: Literal["start", "keep", "stop"]
    id: str = ""
    owner: str = Field(default="", max_length=80)
    pulse: bool = False


class Selection(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=64)
    mode: Literal["P", "V", "L", "R"] = "P"


class ISP(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=64)
    action: Literal["read", "set", "auto"] = "read"
    values: dict[str, int] = Field(default_factory=dict)
    confirmed: bool = False


class Export(BaseModel):
    step: int = Field(default=20, ge=1, le=100000)
    first: int = Field(default=0, ge=0)
    count: int = Field(default=0, ge=0)


class Exposure(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=64)
    us: int = Field(ge=0, le=39840, strict=True)
    iso: int = Field(ge=0, le=6400, strict=True)


class Service:
    def __init__(self, data):
        self.data = Path(data)
        self.cfg = Settings(
            bind="127.0.0.1",
            targets=[],
            folder=str(self.data / "captures"),
            project="项目 001",
        )
        self.paths = {}
        if (self.data / "settings.json").exists():
            saved = json.loads((self.data / "settings.json").read_text(encoding="utf8"))
            self.cfg = Settings(**saved["settings"])
            self.paths = saved["groups"]
        self.lock = threading.RLock()
        self.master = None
        self.devices = {}
        self.task = ""
        self.message = ""
        self.failures = {}
        self.legacy_clock = None
        self.locator = None
        self.temperatures = thermal.Monitor(self)
        self.readings = {}
        self.exposure_errors = {}
        self.read_thread = None
        self.epoch = 0
        self.progress = None
        self.isp_results = {}
        studio.init(self)

    def readback(self, k, p):
        r = self.readings.get(k)
        return r[2] if r and r[0] is p and time.monotonic() - r[1] < 5 else None

    def native_peers(self):
        if not self.master:
            return {}
        with self.master.lock:
            return {
                k: p
                for k, p in {**self.master.waiting, **self.master.active}.items()
                if p.native
            }

    def sample_exposure(self, targets=None, pair=None):
        with self.lock:
            if self.locator:
                return
            peers = self.native_peers() if targets is None else targets
            bind = self.cfg.bind
            epoch = self.epoch

        def one(k):
            with self.lock:
                if (
                    self.locator
                    or self.epoch != epoch
                    or self.temperatures.done.is_set()
                ):
                    return
            try:
                value = native.exposure(bind, peers[k].addr, k, pair)
                error = ""
            except (OSError, ValueError) as exc:
                value = None
                error = str(exc)
            with self.lock:
                if epoch != self.epoch or self.native_peers().get(k) is not peers[k]:
                    return
                self.readings[k] = (peers[k], time.monotonic(), value)
                if pair is not None:
                    self.exposure_errors[k] = error
            return value is not None

        if not peers:
            return 0
        with ThreadPoolExecutor(max_workers=min(40, len(peers))) as pool:
            return sum(bool(ok) for ok in pool.map(one, peers))

    def watch_exposure(self):
        while not self.temperatures.done.wait(0.85):
            with self.lock:
                if not self.master or self.locator or self.task:
                    continue
            self.sample_exposure()

    def set_exposure(self, req):
        with self.lock:
            check(
                self.master
                and self.master.phase in ("idle", "ready")
                and not self.task
                and not self.locator,
                "仅空闲或预备就绪时可调曝光",
            )
            check(
                (not req.us or req.us >= 100) and (not req.iso or req.iso >= 100),
                "快门和 ISO 超出范围",
            )
            available = self.native_peers()
            check(
                len(set(req.ids)) == len(req.ids)
                and all(k in available for k in req.ids),
                "机位已变化，请重新选择",
            )
            targets = {k: available[k] for k in req.ids}
            self.epoch += 1

            def work():
                count = self.sample_exposure(targets, (req.us, req.iso))
                return f"曝光已确认 {count}/{len(targets)} 台" + (
                    "，请检查未确认的机位" if count != len(targets) else ""
                )

            self.launch("正在下发并回读曝光", work, allow_ready=True)

    def persist(self):
        self.data.mkdir(parents=True, exist_ok=True)
        save_json(
            self.data / "settings.json",
            {"settings": self.cfg.model_dump(), "groups": self.paths},
        )

    def busy(self):
        return bool(
            self.locator or self.task or (self.master and self.master.phase != "idle")
        )

    def idle(self):
        check(not self.busy(), "当前操作尚未完成")

    def configure(self, cfg):
        with self.lock:
            self.idle()
            cfg.bind = snap.address(cfg.bind)
            cfg.targets = list(dict.fromkeys(snap.address(x) for x in cfg.targets))
            component(cfg.project)
            check(Path(cfg.folder).is_absolute(), "保存目录必须是本机绝对路径")
            check(cfg.port != cfg.upload_port, "两个接收端口不能相同")
            cfg.aliases = {
                cid(k): v.strip()[:48] for k, v in cfg.aliases.items() if v.strip()
            }
            if self.master:
                check(
                    (cfg.bind, cfg.port, cfg.beacon)
                    == (self.cfg.bind, self.cfg.port, self.cfg.beacon),
                    "修改网卡、端口或信标前请先关闭新版接收",
                )
            if (cfg.bind, cfg.targets) != (self.cfg.bind, self.cfg.targets):
                check(not self.legacy_clock, "请先关闭 SNAP 信标")
                self.devices.clear()
                self.failures.clear()
                self.isp_results.clear()
            self.cfg = cfg
            self.persist()

    def register(self, path):
        key = uuid.uuid4().hex
        self.paths[key] = str(path.resolve())
        self.persist()
        return key

    def group(self, key):
        check(key in self.paths, "找不到本机拍摄组")
        folder = Path(self.paths[key])
        meta = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
        return folder, meta

    def groups(self):
        result = []
        for key in reversed(self.paths):
            try:
                folder, m = self.group(key)
                result.append(
                    {
                        "key": key,
                        "path": str(folder),
                        "title": m["project"],
                        "take": m["take"],
                        "state": m["state"],
                        "mode": m["mode"],
                        "protocol": m.get("protocol", "array"),
                        "cameras": m["cameras"],
                        "files": list(m.get("files", {})),
                        "errors": m.get("errors", {}),
                        "spread": m.get("timing", {}).get(
                            "max_pts_spread_us", m.get("reported_spread_us")
                        ),
                        "profile": m.get("profile"),
                        "counts": m.get("counts", {}),
                        "flagged": m.get("timing", {}).get("flagged_rows"),
                        "transfer": m.get("transfer"),
                        "capacity_stop": m.get("capacity_stop"),
                        "buffer_bytes": m.get("buffer_bytes", {}),
                        "buffer_peak_bytes": m.get("buffer_peak_bytes", {}),
                        "holdover": m.get("timing", {}).get("holdover_frames", {}),
                        "expected": m.get("timing", {}).get("expected_frames"),
                        "timecode": m.get("start_timecode_utc"),
                        "delays": m.get("timing", {}).get("first_pts_after_request_us"),
                        "aliases": m.get("aliases", {}),
                    }
                )
            except (OSError, ValueError, KeyError):
                result.append(
                    {
                        "key": key,
                        "path": self.paths[key],
                        "title": "清单暂不可读",
                        "take": Path(self.paths[key]).name,
                        "state": "review",
                        "mode": "?",
                        "protocol": "?",
                        "cameras": [],
                        "files": [],
                        "errors": {},
                    }
                )
        return result

    def state(self):
        with self.lock:
            peers = []
            phase, error = "off", ""
            if self.master:
                with self.master.lock:
                    phase, _waiting, active, error = self.master.status()
                    peers = [
                        {
                            "id": c,
                            "ip": p.addr,
                            "active": c in active,
                            "yuv": p.yuv,
                            "profiles": p.profiles,
                            "protected": p.thermal,
                            "native": p.native,
                            "max_rate": getattr(p, "max_rate", 65),
                            "capacity": getattr(p, "capacity", 0),
                            "used": getattr(p, "used", 0),
                            "store": getattr(p, "store", False),
                            "raw": getattr(p, "raw", False),
                            "exposure": self.readback(c, p),
                            "exposure_error": self.exposure_errors.get(c, ""),
                            "temperature": self.temperatures.get(c, p.addr),
                        }
                        for c, p in {
                            **self.master.waiting,
                            **self.master.active,
                        }.items()
                    ]
            return {
                "studio": equipment.overview(self),
                "adapter": "cv610",
                "locating": self.locator.state() if self.locator else None,
                "legacy_targets": self.legacy_clock.ids if self.legacy_clock else [],
                "legacy_error": self.legacy_clock.error if self.legacy_clock else "",
                "settings": self.cfg.model_dump(),
                "devices": [
                    dict(r, temperature=self.temperatures.get(k, r["ip"]))
                    for k, r in self.devices.items()
                ],
                "failures": self.failures,
                "peers": peers,
                "phase": phase,
                "task": self.task,
                "message": error or self.message,
                "groups": self.groups(),
                "isp": self.isp_results,
                "active_transfer": self.master.meta.get("transfer")
                if self.master and phase not in ("idle", "off")
                else None,
                "armed_mode": self.master.meta["mode"]
                if self.master and phase not in ("idle", "off")
                else None,
                "received": len(self.progress["files"]) if self.progress else 0,
            }

    def launch(self, name, work, allow_ready=False):
        if allow_ready and self.master and self.master.phase == "ready":
            check(not self.task and not self.locator, "当前操作尚未完成")
        else:
            self.idle()
        self.task, self.message = name, ""

        def worker():
            try:
                msg = work() or "操作完成"
            except Exception as exc:
                msg = "失败 · " + str(exc)
            with self.lock:
                self.message, self.task, self.progress = msg, "", None

        threading.Thread(target=worker, daemon=True).start()

    def quiet_peers(self, quiet):
        with self.lock:
            if not self.master or not self.locator:
                return
            with self.master.lock:
                for k, p in self.master.waiting.items():
                    if k != self.locator.cam and getattr(p, "standby", False):
                        try:
                            p.send("QUIET" if quiet else "RESUME")
                        except OSError:
                            pass

    def finish_locator(self, job):
        with self.lock:
            if self.locator is not job:
                return
            self.quiet_peers(False)
            self.locator = None
            if self.master:
                self.master.silenced = False
            if self.legacy_clock:
                self.legacy_clock.paused.clear()
            self.message = (
                "查找结束，已恢复控制台通信"
                if not job.error
                else "查找失败 · " + job.error
            )

    def locate(self, req):
        with self.lock:
            if req.action == "stop":
                if self.locator and (not req.owner or req.owner == self.locator.owner):
                    self.locator.stop.set()
                return
            if req.action == "keep":
                check(self.locator and self.locator.owner == req.owner, "查找已结束")
                self.locator.deadline = time.monotonic() + 7
                return
            self.idle()
            check(bool(req.owner), "缺少页面标识")
            ip = self.devices.get(req.id, {}).get("ip")
            direct = False
            burst = False
            if self.master:
                with self.master.lock:
                    peer = self.master.waiting.get(req.id)
                    if peer:
                        direct = peer.native
                        burst = getattr(peer, "standby", False)
                        check(not ip or ip == peer.addr, "机位地址冲突，请重新查询")
                        ip = peer.addr
            check(bool(ip), "请先查询相机或等待机位接入")
            job = Locator(
                self.cfg.bind,
                req.id,
                ip,
                req.owner,
                req.pulse,
                self.finish_locator,
                direct,
                burst,
                lambda: self.quiet_peers(True),
            )
            if self.legacy_clock:
                self.legacy_clock.paused.set()
            if self.master:
                self.master.silenced = True
            self.message = ""
            self.locator = job
            self.epoch += 1
            self.quiet_peers(True)
            job.thread.start()

    def legacy(self, req):
        with self.lock:
            self.idle()
            if req is None:
                if self.legacy_clock:
                    self.legacy_clock.close()
                self.legacy_clock = None
                self.message = "已停止 SNAP 信标"
                return
            check(not self.master and not self.legacy_clock, "请先关闭其他接收或信标")
            rows = self.selected(req.ids)
            for row in rows:
                check(
                    snap.identify(self.cfg.bind, row["ip"])["mac"] == row["mac"],
                    "机位身份已变化",
                )
            self.legacy_clock = snap.PhaseClock(self.cfg.bind, rows)
            self.message = "正在向所选机位发送信标，锁相状态以拍摄回报为准"

    def discover(self):
        with self.lock:
            check(not self.legacy_clock, "请先关闭 SNAP 信标")
            check(self.cfg.targets, "请先填写相机 IP")

            def work():
                found, errors = {}, {}

                def one(ip):
                    try:
                        r = snap.identify(self.cfg.bind, ip)
                        return ip, r, None
                    except Exception as exc:
                        return ip, None, str(exc)

                with ThreadPoolExecutor(max_workers=40) as pool:
                    for ip, row, error in pool.map(one, self.cfg.targets):
                        if error:
                            errors[ip] = error
                        elif row["id"] in found:
                            errors[ip] = "相机编号冲突"
                        else:
                            found[row["id"]] = row
                with self.lock:
                    self.devices, self.failures, self.isp_results = found, errors, {}
                    self.temperatures.start()
                studio.monitor(self)
                return f"已核对 {len(found)} 台，未接入 {len(errors)} 台"

            self.launch("查询相机", work)

    def selected(self, ids):
        check(
            len(ids) == len(set(ids)) and all(x in self.devices for x in ids),
            "请重新查询并选择机位",
        )
        return [self.devices[x] for x in ids]

    def settings_isp(self, req):
        with self.lock:
            rows = self.selected(req.ids)
            check(req.action == "read" or req.confirmed, "写入相机配置需明确确认")

            def work():
                def one(row):
                    ip = row["ip"]
                    try:
                        fresh = snap.identify(self.cfg.bind, ip)
                        check(fresh["mac"] == row["mac"], "相机身份已变化")
                        if req.action == "read":
                            config = snap.isp(ip, "GETISP")
                        else:
                            config = snap.apply_isp(
                                ip, req.values, req.action == "auto"
                            )
                        try:
                            live = snap.isp(ip, "GETISPLIVE")
                        except (OSError, ValueError):
                            live = "本机未提供实时值"
                        return row["id"], {"config": config, "live": live}
                    except Exception as exc:
                        return row["id"], {"error": str(exc)}

                with ThreadPoolExecutor(max_workers=12) as pool:
                    results = dict(pool.map(one, rows))
                with self.lock:
                    self.isp_results.update(results)
                return f"ISP 回读成功 {sum('error' not in x for x in results.values())}/{len(rows)}"

            self.launch("核对相机参数", work)

    def photo(self, ids):
        with self.lock:
            self.idle()
            rows = self.selected(ids)
            for row in rows:
                reading = self.temperatures.get(row["id"], row["ip"])
                check(
                    not reading or reading["state"] in ("normal", "warning"),
                    "机位正在降温或测温异常",
                )
            check(
                not self.legacy_clock or set(ids) == set(self.legacy_clock.ids),
                "机位选择已变化，请停止信标后重新选择",
            )
            name = (
                time.strftime("%Y%m%d_%H%M%SZ", time.gmtime())
                + "_SNAP_"
                + uuid.uuid4().hex[:8]
            )
            folder = Path(self.cfg.folder) / self.cfg.project / name
            folder.mkdir(parents=True)
            meta = {
                "project": self.cfg.project,
                "take": name,
                "protocol": "snap",
                "phase_requested": bool(self.legacy_clock),
                "mode": "P",
                "state": "preparing",
                "cameras": ids,
                "addresses": {r["id"]: r["ip"] for r in rows},
                "aliases": self.cfg.aliases,
                "files": {},
                "errors": {},
            }
            save_json(folder / "manifest.json", meta)
            self.register(folder)
            self.progress = meta

            def work():
                try:
                    snap.shoot(self.cfg.bind, rows, folder, meta, self.cfg.upload_port)
                except Exception as exc:
                    meta["state"] = "review"
                    meta["errors"]["capture"] = str(exc)
                    raise
                finally:
                    save_json(folder / "manifest.json", meta)
                return f"已收到 {len(meta['files'])}/{len(rows)} 张照片，结果见拍摄组"

            self.launch("拍照与回传", work)

    def array(self, op, selection=None):
        with self.lock:
            check(not self.locator, "请先停止查找")
            check(not self.task, "后台操作尚未完成")
            self.message = ""
            if op == "listen":
                check(not self.legacy_clock, "请先关闭 SNAP 信标")
                check(self.master is None, "已在接收")
                self.master = capture.Master(
                    self.cfg.bind, self.cfg.port, self.cfg.beacon
                )
                self.temperatures.start()
                studio.monitor(self)
                if self.read_thread is None:
                    self.read_thread = threading.Thread(
                        target=self.watch_exposure, daemon=True
                    )
                    self.read_thread.start()
                return
            m = self.master
            check(m is not None, "请先启动新版接收")
            if op == "close":
                self.idle()
                m.close()
                self.master = None
            elif op == "arm":
                check(selection is not None, "请选择机位")
                self.epoch += 1
                self.readings.clear()
                with m.lock:
                    for k in selection.ids:
                        peer = m.waiting.get(k)
                        if peer and peer.thermal:
                            r = self.temperatures.get(k, peer.addr)
                            check(r is not None, k + " 等待有效温度，请检查 UDP 9861")
                            check(
                                r["state"] in ("normal", "warning"),
                                k + " 正在降温或测温异常",
                            )

                def work():
                    m.arm(
                        self.cfg.folder,
                        self.cfg.project,
                        selection.ids,
                        selection.mode,
                        self.cfg.rate * 1000,
                        self.cfg.keep,
                        self.cfg.profile,
                        self.cfg.transfer,
                        gop=self.cfg.gop,
                    )
                    m.meta["aliases"] = self.cfg.aliases
                    try:
                        m.meta["imaging"] = {
                            k: equipment.color(self.cfg.bind, p)
                            for k, p in m.active.items()
                            if getattr(p, "pro", False)
                        }
                    except Exception:
                        m.reset("画质回读失败")
                        raise
                    self.sample_exposure()
                    return "机位已就绪，请同步触发"

                self.launch("等待全部机位就绪", work)
            elif op == "go":
                check(not self.task, "请等待当前任务结束")
                check(m.phase == "ready", "请先预备")
                m.meta["exposure_readback"] = {
                    k: self.readback(k, p) for k, p in m.active.items() if p.native
                }
                self.register(m.start())
            elif op == "stop":
                m.stop()
            elif op == "cancel":
                check(not self.task, "请使用当前任务的取消按钮")
                check(m.phase == "ready", "只可取消尚未触发的预备")
                m.reset()
            else:
                raise ValueError("未知操作")

    def close(self):
        with self.lock:
            self.temperatures.done.set()
            if self.locator:
                self.locator.stop.set()
            if self.legacy_clock:
                self.legacy_clock.close()
            self.legacy_clock = None
            if self.master:
                self.master.close()
            self.master = None


service = Service(DATA)


def invoke(fn, *args):
    try:
        fn(*args)
        return service.state()
    except (ValueError, OSError, KeyError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/studio")
def pro(req: studio.Request):
    return invoke(studio.execute, service, req)


@router.get("/board.png")
def board_png():
    from .vision import pattern

    return Response(
        pattern(),
        media_type="image/png",
        headers={"Content-Disposition": "attachment; filename=charuco-7x10.png"},
    )


@router.get("/state")
def state():
    return service.state()


@router.post("/settings")
def settings(cfg: Settings):
    return invoke(service.configure, cfg)


@router.post("/locate")
def locate(req: Locate):
    return invoke(service.locate, req)


@router.post("/legacy-clock")
def legacy_clock(req: Selection | None = None):
    return invoke(service.legacy, req)


@router.post("/discover")
def discover():
    return invoke(service.discover)


@router.post("/snap")
def photo(req: Selection):
    if req.mode != "P":
        raise HTTPException(400, "旧协议仅支持拍照")
    return invoke(service.photo, req.ids)


@router.post("/isp")
def isp(req: ISP):
    return invoke(service.settings_isp, req)


@router.post("/exposure")
def set_exposure(req: Exposure):
    return invoke(service.set_exposure, req)


@router.post("/array/{op}")
def array(op: str, req: Selection | None = None):
    return invoke(service.array, op, req)


@router.get("/preview/{camera}")
def preview(camera: str, full: bool = False, fresh: bool = False):
    with service.lock:
        direct = False
        bind = service.cfg.bind
        if service.locator:
            raise HTTPException(409, "查找期间暂停监看")
        ip = service.devices.get(camera, {}).get("ip")
        if service.master:
            with service.master.lock:
                peer = service.master.active.get(camera) or service.master.waiting.get(
                    camera
                )
                if peer:
                    ip = peer.addr
                    direct = peer.native
                if camera in service.master.active:
                    full = False
        if not ip:
            raise HTTPException(404, "等待机位连接或重新查询")
    try:
        data = (
            native.preview(bind, ip, camera, full)
            if direct
            else snap.preview(ip, full, fresh)
        )
        return Response(
            data,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Digest": hashlib.blake2s(data, digest_size=12).hexdigest(),
            },
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/live/{camera}")
async def live(camera: str):
    with service.lock:
        peer = service.native_peers().get(camera)
        if service.locator or not peer:
            raise HTTPException(409, "等待机位接入")
        bind = service.cfg.bind

    async def packets():
        writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(peer.addr, native.PORT, local_addr=(bind, 0)), 2
            )
            writer.write(f"LIVE {camera}\n".encode("ascii"))
            await writer.drain()
            while True:
                with service.lock:
                    if (
                        service.locator
                        or service.native_peers().get(camera) is not peer
                    ):
                        return
                header = await asyncio.wait_for(reader.readexactly(4), 2)
                length = struct.unpack(">I", header)[0]
                if not 4 <= length <= 2097152:
                    return
                data = await asyncio.wait_for(reader.readexactly(length), 2)
                yield header + data
        except (OSError, asyncio.IncompleteReadError):
            return
        finally:
            if writer:
                writer.close()

    return StreamingResponse(
        packets(),
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/groups/{key}/file/{name}")
def media(key: str, name: str):
    try:
        folder, m = service.group(key)
        if name == "manifest":
            path = folder / "manifest.json"
        elif name == "alignment":
            path = folder / "alignment.csv"
        elif name in m["files"]:
            path = folder / m["files"][name]["path"]
            check(
                path.suffix.lower() in (".jpg", ".mov", ".png", ".dng"), "不支持的素材"
            )
        else:
            raise ValueError("没有该文件")
        check(
            path.resolve().is_relative_to(folder.resolve()) and path.is_file(),
            "文件不存在",
        )
        return FileResponse(
            path, filename=path.name if path.suffix.lower() == ".dng" else None
        )
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/groups/{key}/open")
def reveal(key: str):
    def work():
        folder, _ = service.group(key)
        if sys.platform == "win32":
            os.startfile(folder)
        else:
            subprocess.Popen(
                ["open" if sys.platform == "darwin" else "xdg-open", str(folder)]
            )

    return invoke(work)


@router.post("/groups/{key}/export")
def frames(key: str, req: Export):
    def schedule():
        with service.lock:
            folder, m = service.group(key)
            check(m["mode"] == "V" and m["state"] == "complete", "请先选择完整录像")
            service.launch(
                "导出多视角 PNG",
                lambda: "已导出 " + str(export(folder, req.step, req.first, req.count)),
            )

    return invoke(schedule)
