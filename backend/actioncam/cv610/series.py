"""Bounded RAW pre-roll, exposure brackets and scheduled captures."""

import csv
import json
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import capture as c
from . import equipment as eq
from . import native
from .capture import check, save_json


def wait(s, test, timeout=30, cancel=True):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cancel and s.abort.is_set():
            raise ValueError("已取消后续拍摄")
        if test():
            return
        time.sleep(0.04)
    raise ValueError("等待机位或触发超时")


def arm(s, ids, mode, burst=None):
    m = s.master
    cfg = s.cfg
    wait(
        s,
        lambda: all(
            k in m.waiting and s.temperatures.get(k, m.waiting[k].addr) for k in ids
        ),
    )
    with s.lock:
        for k in ids:
            p = m.waiting[k]
            t = s.temperatures.get(k, p.addr)
            check(t and t["state"] in ("normal", "warning"), k + " 测温异常")
    m.arm(
        cfg.folder,
        cfg.project,
        ids,
        mode,
        cfg.rate * 1000,
        cfg.keep,
        cfg.profile,
        cfg.transfer,
        burst=burst,
    )
    m.meta["aliases"] = cfg.aliases
    m.meta["imaging"] = {k: eq.color(cfg.bind, p) for k, p in m.active.items()}


def collect_slots(p, total):
    for j in range(total):
        meta = list(map(int, p.line("RAWMETA")))
        a = p.line("FRAME")
        check(
            len(meta) == 15 and len(a) == 7 and int(a[0]) == j and a[5] == "bggr10",
            "RAW 帧头无效",
        )
        pts, utc, rtt, size = map(int, a[1:5])
        stride = int(a[6])
        check(
            4800 <= stride <= 7680 and size == stride * 2160 and 0 <= rtt <= 10000,
            "RAW 布局或时钟无效",
        )
        yield (
            j,
            {
                "format": "bggr10",
                "width": 3840,
                "height": 2160,
                "bit_depth": 10,
                "stride": stride,
                "utc_us": utc,
                "exposure_us": meta[0],
                "iso": meta[1],
                "wb": meta[2:5],
                "illuminant": meta[5],
                "matrix": meta[6:],
            },
            pts,
            rtt,
            size,
        )
    check(p.line("DONE") == [str(total)], "连拍数量不符")


def burst(s, ids, total, pre):
    m = s.master
    cfg = s.cfg
    base = Path(cfg.folder) / c.component(cfg.project)
    base.mkdir(parents=True, exist_ok=True)
    check(
        shutil.disk_usage(base).free > len(ids) * total * 43000000 + 512 * 1024**2,
        "连拍空间不足",
    )
    arm(s, ids, "R", (total, pre))
    s.advanced.update(ready=True, status="已在 DDR 循环预拍，等待触发，最长 90 秒")
    wait(s, lambda: s.fire.is_set() or m.phase != "ready", 90)
    s.advanced.update(ready=False, status="接收 RAW 连拍并生成 DNG")
    check(
        m.phase == "ready" and len(m.active) == len(ids), "预备已取消，请检查温度及连接"
    )
    m.phase = "shooting"
    target = s.trigger_us
    prefix = (
        time.strftime("%Y%m%d_%H%M%SZ", time.gmtime(target // 1000000))
        + "_B_"
        + uuid.uuid4().hex[:8]
    )
    peers = list(m.active.values())
    for p in peers:
        p.send("GO " + str(target))
    roots = []
    metas = []
    for j in range(total):
        folder = base / (prefix + f"_{j:02d}")
        for d in ("spool", "timing"):
            (folder / d).mkdir(parents=True)
        r = dict(
            m.meta,
            errors={},
            files={},
            counts={},
            state="receiving",
            take=folder.name,
            burst_id=prefix,
            burst_offset=j - pre,
            trigger_us=target,
            requested_us=target,
            start_us=target + (j - pre) * 40000,
        )
        roots.append(folder)
        metas.append(r)
        save_json(folder / "manifest.json", r)
        with s.lock:
            s.register(folder)

    def receive(p):
        for j, info, pts, rtt, size in collect_slots(p, total):
            check((info["utc_us"] < target) == (j < pre), "触发窗口不符")
            folder = roots[j]
            raw = folder / "spool" / (p.id + ".raw")
            data = p.f.read(size)
            check(len(data) == size, "RAW 传输中断")
            raw.write_bytes(data)
            save_json(raw.with_suffix(".json"), info)
            metas[j]["counts"][p.id] = 1
            metas[j].setdefault("samples", {})[p.id] = [pts, info["utc_us"], rtt, size]

    try:
        with ThreadPoolExecutor(max_workers=len(ids)) as pool:
            list(pool.map(receive, peers))
        m.phase = "packing"
        for j, (folder, r) in enumerate(zip(roots, metas)):
            times = [x[1] for x in r["samples"].values()]
            r["start_us"] = (min(times) + max(times)) // 2
            r["start_timecode_utc"] = tc = c.tc(r["start_us"], 25)
            for k, (pts, utc, rtt, size) in r["samples"].items():
                with (folder / "timing" / (k + ".csv")).open("w", newline="") as f:
                    w = csv.writer(f)
                    w.writerow(
                        [
                            "seq",
                            "device_pts_us",
                            "utc_us",
                            "rtt_us",
                            "nominal_tc",
                            "offset_bytes",
                            "bytes",
                            "holdover_ms",
                        ]
                    )
                    w.writerow([0, pts, utc, rtt, tc, 0, size, 0])
                if j:
                    gap = pts - metas[j - 1]["samples"][k][0]
                    r.setdefault("burst_gap_us", {})[k] = gap
                    if not 20000 < gap < 60000:
                        r["errors"]["cadence_" + k] = f"相邻 RAW 间隔 {gap} µs"
            c.finalize(folder, r, True)
        bad = sum(r["state"] != "complete" for r in metas)
        return f"已接收 {total} 组 RAW，其中预拍 {pre} 组，待复核 {bad} 组"
    except Exception as e:
        for folder, r in zip(roots, metas):
            if r["state"] == "receiving":
                r["state"] = "review"
                r["errors"]["burst"] = str(e)
                save_json(folder / "manifest.json", r)
        raise


def single(s, ids, mode, exposure=None, due=None):
    m = s.master
    arm(s, ids, mode)
    if exposure:
        for p in m.active.values():
            check(
                eq.command(s.cfg.bind, p, "TEMPSET %d %d" % exposure) == ["OK"],
                "临时曝光失败",
            )
        time.sleep(0.55)
    measured = {k: native.exposure(s.cfg.bind, p.addr, k) for k, p in m.active.items()}
    if exposure:
        for a in measured.values():
            check(
                abs(a["actual_us"] - exposure[0]) <= max(100, exposure[0] * 0.12)
                and abs(a["actual_iso"] - exposure[1]) <= exposure[1] * 0.3,
                "曝光未稳定，已停止包围拍摄",
            )
    m.meta["exposure_readback"] = measured
    if due:
        m.meta["scheduled_utc_us"] = round(due * 1e6)
    if due:
        check(time.time() < due + 0.08, "错过计划触发时刻，停止后续任务")
        while time.time() < due:
            if s.abort.wait(min(0.03, max(0, due - time.time()))):
                raise ValueError("已取消")
    check(not s.abort.is_set(), "已取消")
    with s.lock:
        folder = m.start()
        s.register(folder)
    wait(s, lambda: m.phase == "idle", 180, False)
    r = json.loads((folder / "manifest.json").read_text("utf8"))
    check(r["state"] == "complete", "有机位需复核，已暂停后续任务")
    return folder, r


def bracket(s, ids, us, iso, step, count):
    values = [round(us * 2 ** (step * i)) for i in range(-(count // 2), count // 2 + 1)]
    check(
        min(values) >= 100 and max(values) <= 39840 and 100 <= iso <= 6400,
        "请调整中心快门、ISO 或档距，确保全部曝光有效",
    )
    shots = []
    for i, t in enumerate(values):
        s.advanced["status"] = f"包围曝光 {i + 1}/{count} · {t} µs"
        shots.append(single(s, ids, "R", (t, iso)))
    from . import vision

    dest = shots[0][0].parent / ("HDR_" + uuid.uuid4().hex[:10])
    dest.mkdir()
    save_json(
        dest / "sources.json",
        [{"take": m["take"], "readback": m["exposure_readback"]} for _, m in shots],
    )
    for k in ids:
        vision.hdr(
            [
                (folder / r["files"][k]["path"], r["exposure_readback"][k]["actual_us"])
                for folder, r in shots
            ],
            dest,
            k,
        )
    return "静物 HDR 已合成，原片保留 · " + str(dest)


def schedule(s, ids, mode, count, interval, first):
    check(mode in ("R", "P", "L"), "定时拍摄仅支持照片")
    first = first or time.time() + 5
    check(time.time() - 1 < first < time.time() + 86400, "起拍时间须在未来 24 小时内")
    folder = Path(s.cfg.folder)
    folder.mkdir(parents=True, exist_ok=True)
    check(
        shutil.disk_usage(folder).free > len(ids) * count * 45e6 + 512 * 1024**2,
        "计划容量不足",
    )
    for i in range(count):
        due = first + i * interval
        s.advanced["status"] = f"定时拍摄 {i + 1}/{count} · " + time.strftime(
            "%H:%M:%S", time.localtime(due)
        )
        while time.time() < due - 4:
            if s.abort.wait(0.15):
                raise ValueError("已取消")
        single(s, ids, mode, due=due)
    return f"已归档 {count} 组定时照片"
