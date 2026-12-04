"""PC master clock, array coordinator and loss-detecting recorder. Python 3.9+."""

from . import storage

import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from itertools import zip_longest
from pathlib import Path

BASE = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[3]
)
PERIOD = 50000
LIMIT = 50000


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def component(s):
    check(
        isinstance(s, str)
        and 1 <= len(s) <= 64
        and s == s.strip()
        and not s.endswith(".")
        and not re.search(r'[<>:"/\\|?*\x00-\x1f]', s)
        and not re.fullmatch(
            r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", s.split(".")[0].rstrip()
        ),
        "无效的项目名或设备名",
    )
    return s


def cid(s):
    check(
        re.fullmatch("[a-z0-9_-]{1,32}", s),
        "相机编号仅支持小写英文、数字、短横线和下划线",
    )
    return component(s)


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(2**20), b""):
            h.update(b)
    return h.hexdigest()


def utc(us):
    sec, sub = divmod(us, 1000000)
    return (
        dt.datetime.fromtimestamp(sec, dt.UTC).strftime("%Y-%m-%dT%H:%M:%S")
        + f".{sub:06d}Z"
    )


PROFILES = {
    "4k20": (3840, 2160, 20),
    "4k25": (3840, 2160, 25),
    "4k26avc": (3840, 2160, 26),
    "4k26hevc": (3840, 2160, 26),
    "1440p60": (2560, 1440, 60),
    "1080p60": (1920, 1080, 60),
}


def frame_us(i, fps):
    return (i * 1_000_000 + fps // 2) // fps


def frame_index(us, fps):
    return (us * fps + 500_000) // 1_000_000


def tc(us, fps=20):
    sec, frame = divmod(frame_index(us, fps), fps)
    return time.strftime("%H:%M:%S", time.gmtime(sec)) + f":{frame:02d}"


def grid(us, fps=20):
    return frame_us((us * fps + 999_999) // 1_000_000, fps)


def aligned_start(earliest, fps, phases):
    """Place the common capture window around the shortest arc of peer phases."""
    if not phases:
        return grid(earliest, fps)
    points = sorted((x * fps) % 1_000_000 for x in phases)
    pairs = list(zip(points, points[1:] + [points[0] + 1_000_000]))
    left, right = max(pairs, key=lambda p: p[1] - p[0])
    center = ((right + left + 1_000_000) // 2) % 1_000_000
    return earliest + ((center - earliest * fps) % 1_000_000 + fps // 2) // fps


def precise_utc_ns():
    if sys.platform != "win32":
        return time.time_ns()
    import ctypes

    ticks = ctypes.c_ulonglong()
    ctypes.windll.kernel32.GetSystemTimePreciseAsFileTime(ctypes.byref(ticks))
    return (ticks.value - 116444736000000000) * 100


class Clock:
    """Python 3.12 on Windows uses a 15.625 ms tick for monotonic_ns.
    Anchor QPC to precise UTC using the narrowest bracket at startup."""

    def __init__(self):
        samples = []
        for _ in range(12):
            a = time.perf_counter_ns()
            utc = precise_utc_ns()
            b = time.perf_counter_ns()
            samples.append((b - a, utc - (a + b) // 2))
        self.offset = min(samples)[1]

    def now(self):
        return (self.offset + time.perf_counter_ns()) // 1000


def tool(name):
    files = [
        os.getenv("ARRAY_" + name.upper()),
        BASE / "bin" / (name + ".exe"),
        shutil.which(name),
    ]
    if name == "ffmpeg":
        files.extend(
            (BASE.parent / "新版固件" / "构建依赖" / "ff").glob("**/ffmpeg*.exe")
        )
        try:
            import imageio_ffmpeg

            files.append(imageio_ffmpeg.get_ffmpeg_exe())
        except (ImportError, RuntimeError):
            pass
    for x in files:
        if x and Path(x).is_file():
            return str(x)
    raise FileNotFoundError(name)


def run(args):
    p = subprocess.run(
        args,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if p.returncode:
        raise ValueError(p.stderr.decode("utf8", "replace")[-1000:])
    return p.stdout


def probe(path):
    return json.loads(
        run(
            [
                tool("ffprobe"),
                "-v",
                "error",
                "-count_packets",
                "-show_streams",
                "-of",
                "json",
                str(path),
            ]
        )
    )["streams"]


YUV_BYTES = 3840 * 2160 * 3 // 2
SOURCE_EXT = {"R": ".raw", "P": ".jpg", "V": ".hevc", "L": ".yuv"}


def develop(folder, cam, n):
    """Always retain the original ISP planes. The RGB conversion assumes video range."""
    src = folder / "spool" / (cam + ".yuv")
    info = json.loads(src.with_suffix(".json").read_text(encoding="utf8"))
    check(n == 1 and src.stat().st_size == YUV_BYTES, "4K YUV 长度不符")
    fmt, matrix = info["format"], info["matrix"]
    check(
        fmt in ("nv12", "nv21") and matrix in ("bt601", "bt709", "bt2020", "unknown"),
        "YUV 格式不符",
    )
    if matrix == "unknown":
        matrix = "bt709"
    dest = folder / "images" / (cam + ".png")
    dest.parent.mkdir(exist_ok=True)
    tmp = dest.with_suffix(".partial.png")
    run(
        [
            tool("ffmpeg"),
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-f",
            "rawvideo",
            "-pixel_format",
            fmt,
            "-video_size",
            "3840x2160",
            "-i",
            str(src),
            "-frames:v",
            "1",
            "-vf",
            f"scale=in_color_matrix={matrix}:in_range=tv:out_range=pc,format=rgb24",
            "-compression_level",
            "2",
            "-threads",
            "1",
            str(tmp),
        ]
    )
    tmp.replace(dest)
    return dict(
        path=dest.relative_to(folder).as_posix(),
        bytes=dest.stat().st_size,
        sha256=digest(dest),
        source=src.relative_to(folder).as_posix(),
        source_sha256=digest(src),
        **info,
        png_matrix=matrix,
        png_range_assumed="limited",
    )


def package(folder, cam, mode, start, n, profile="4k20", codec="hevc"):
    width, height, fps = PROFILES[profile]
    scale = fps * 1000
    if mode == "R":
        from . import dng

        return dng.package(folder, cam, n)
    if mode == "L":
        return develop(folder, cam, n)
    raw = (
        folder
        / "spool"
        / (cam + (".h264" if mode == "V" and codec == "h264" else SOURCE_EXT[mode]))
    )
    dest = (
        folder
        / ("images" if mode == "P" else "videos")
        / (cam + (".jpg" if mode == "P" else ".mov"))
    )
    dest.parent.mkdir(exist_ok=True)
    if mode == "P":
        source = raw if raw.exists() else dest
        streams = probe(source)
        check(n == 1 and streams[0]["codec_name"] == "mjpeg", "JPEG 校验失败")
        run(
            [
                tool("ffmpeg"),
                "-v",
                "error",
                "-xerror",
                "-i",
                str(source),
                "-frames:v",
                "1",
                "-f",
                "null",
                "-",
            ]
        )
        check(
            (streams[0]["width"], streams[0]["height"]) == (3840, 2160), "照片尺寸错误"
        )
        if source != dest:
            source.replace(dest)
    else:
        tmp = dest.with_suffix(".partial.mov")
        run(
            [
                tool("ffmpeg"),
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-fflags",
                "+genpts",
                "-r",
                str(fps),
                "-f",
                codec,
                "-i",
                str(raw),
                "-map",
                "0:v:0",
                "-c:v",
                "copy",
                "-tag:v",
                "avc1" if codec == "h264" else "hvc1",
                "-timecode",
                tc(start, fps),
                "-write_tmcd",
                "1",
                "-metadata",
                "creation_time=" + utc(start),
                "-video_track_timescale",
                str(scale),
                str(tmp),
            ]
        )
        streams = probe(tmp)
        v = next(s for s in streams if s["codec_type"] == "video")
        check(
            v["codec_name"] == codec and (v["width"], v["height"]) == (width, height),
            "录像格式错误",
        )
        check(
            int(v["nb_read_packets"]) == n and v["avg_frame_rate"] == f"{fps}/1",
            "录像帧数或帧率不符",
        )
        check(v["time_base"] == f"1/{scale}", "录像时间基准错误")
        pts = run(
            [
                tool("ffprobe"),
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "packet=pts",
                "-of",
                "csv=p=0",
                str(tmp),
            ]
        ).splitlines()
        check(
            len(pts) == n and all(int(t) == i * 1000 for i, t in enumerate(pts)),
            "MOV 帧时间轴不连续",
        )
        check(
            any(
                s.get("codec_tag_string") == "tmcd"
                and s.get("tags", {}).get("timecode") == tc(start, fps)
                for s in streams
            ),
            "MOV 时间码校验失败",
        )
        tmp.replace(dest)
    return {
        "path": dest.relative_to(folder).as_posix(),
        "bytes": dest.stat().st_size,
        "sha256": digest(dest),
    }


def audit(folder, meta):
    cams = meta["cameras"]
    fps = meta.get("fps", 20)
    start = meta["start_us"]
    mode = meta["mode"]
    expected = 1 if mode != "V" else frame_index(meta["end_us"] - start, fps)
    check(expected > 0, "空的拍摄区间")
    worst = 0
    bound = 0
    n = 0
    bad = 0
    invalid = set()
    held = {c: 0 for c in cams}
    oldest = {c: 0 for c in cams}
    first_delays = []
    previous = {}
    with ExitStack() as stack:
        readers = [
            csv.DictReader(
                stack.enter_context((folder / "timing" / (c + ".csv")).open(newline=""))
            )
            for c in cams
        ]
        out = csv.writer(
            stack.enter_context((folder / "alignment.csv").open("w", newline=""))
        )
        out.writerow(
            [
                "frame",
                "timecode_utc",
                "nominal_utc_us",
                "spread_us",
                "spread_plus_half_rtt_us",
                "status",
            ]
        )
        for i, group in enumerate(zip_longest(*readers)):
            nominal = start + frame_us(i, fps)
            stamps = []
            lo = []
            hi = []
            issues = []
            for c, r in zip(cams, group):
                if r is None:
                    invalid.add(c)
                    issues.append(c + " missing")
                    continue
                age = int(r.get("holdover_ms") or 0)
                if age:
                    held[c] += 1
                    oldest[c] = max(oldest[c], age)
                    issues.append(c + " clock_holdover")
                t = int(r["utc_us"])
                e = (int(r["rtt_us"]) + 1) // 2
                if i == 0:
                    first_delays.append(t - meta["requested_us"])
                if (
                    c in previous
                    and not 500000
                    < (int(r["device_pts_us"]) - previous[c]) * fps
                    < 1500000
                ):
                    issues.append(c + " cadence")
                    invalid.add(c)
                previous[c] = int(r["device_pts_us"])
                if int(r["seq"]) != i:
                    issues.append(c + " sequence")
                    invalid.add(c)
                if not -500000 <= (t - nominal) * fps < 500000:
                    issues.append(c + " off_grid")
                    # A continuous track can still be viewed. Flag it for review
                    # and withhold aligned export when the nominal grid is missed.
                stamps.append(t)
                lo.append(t - e)
                hi.append(t + e)
            spread = max(stamps) - min(stamps)
            unc = max(hi) - min(lo)
            if spread >= LIMIT:
                issues.append("spread")
            if unc >= LIMIT:
                issues.append("clock_margin")
            if i >= expected:
                issues.append("extra")
            worst = max(worst, spread)
            bound = max(bound, unc)
            n += 1
            bad += int(bool(issues))
            out.writerow(
                [i, tc(nominal, fps), nominal, spread, unc, " ".join(issues) or "ok"]
            )
    if n != expected:
        invalid.update(cams)
    return {
        "holdover_frames": held,
        "max_holdover_ms": oldest,
        "expected_frames": expected,
        "rows": n,
        "flagged_rows": bad + max(0, expected - n),
        "max_pts_spread_us": worst,
        "first_pts_after_request_us": [min(first_delays), max(first_delays)]
        if first_delays
        else None,
        "max_with_half_rtt_us": bound,
        "invalid_timeline": sorted(invalid),
        "optically_verified": False,
    }


# Serialize exceptional full decodes. Normal remuxing stays stream-copy only.
_decode_slot = threading.Lock()


def verify_video(path, expected):
    """Prefer NVDEC with GPU-resident frames. Require successful full decode and exact count."""
    with _decode_slot:
        for name, opts in (
            ("NVDEC", ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]),
            ("CPU", ["-threads", "4"]),
        ):
            try:
                args = [
                    tool("ffmpeg"),
                    "-nostdin",
                    "-v",
                    "error",
                    "-xerror",
                    "-nostats",
                    "-progress",
                    "pipe:1",
                    "-filter_threads",
                    "1",
                    *opts,
                    "-err_detect",
                    "explode",
                    "-i",
                    str(path),
                    "-map",
                    "0:v:0",
                    "-fps_mode",
                    "passthrough",
                    "-f",
                    "null",
                    "-",
                ]
                result = subprocess.run(
                    args,
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
                )
                check(
                    result.returncode == 0 and not result.stderr.strip(),
                    result.stderr.decode("utf8", "replace")[-700:] or "解码失败",
                )
                stats = dict(
                    line.split("=", 1)
                    for line in result.stdout.decode("ascii", "replace").splitlines()
                    if "=" in line
                )
                check(
                    stats.get("progress") == "end"
                    and int(stats.get("frame", "-1")) == expected,
                    "解码帧数不符",
                )
                return name
            except (ValueError, OSError):
                if name == "CPU":
                    raise
    raise ValueError("未完成视频校验")


def recover_prefix(folder, meta, cam):
    """Only remux a complete, contiguous prefix backed by the original timing log."""
    codec = meta.get("codec", "hevc")
    src = folder / "spool" / (cam + (".h264" if codec == "h264" else ".hevc"))
    end = n = 0
    last = None
    with (folder / "timing" / (cam + ".csv")).open(newline="") as f:
        for row in csv.DictReader(f):
            t = int(row["device_pts_us"])
            check(
                int(row["seq"]) == n
                and int(row["offset_bytes"]) == end
                and int(row["bytes"]) > 0,
                "片段索引不连续",
            )
            check(
                last is None or 500000 < (t - last) * meta["fps"] < 1500000,
                "片段存在跳帧",
            )
            last = t
            end += int(row["bytes"])
            n += 1
    check(n and end == src.stat().st_size, "没有与时间索引一致的片段")
    data = package(folder, cam, "V", meta["start_us"], n, meta["profile"], codec)
    data["verified_decoder"] = verify_video(folder / data["path"], n)
    data.update(partial=True, recovered_frames=n)
    meta["files"][cam] = data
    meta["counts"][cam] = n
    reason = meta["errors"].get(cam, "本机时间轴与整组计划不符").rstrip("。")
    meta["errors"][cam] = f"{reason}。已恢复连续的 {n} 帧，请核对片段"


def finalize(folder, meta, keep_raw=False):
    meta["state"] = "checking"
    save_json(folder / "manifest.json", meta)
    try:
        check(
            meta["mode"] != "V" or meta.get("end_us") is not None,
            "录像在收到停止时间前中断，保留原码流",
        )
        stats = meta["timing"] = audit(folder, meta)

        def work(c):
            if c in stats["invalid_timeline"] or c in meta["errors"]:
                # A group length mismatch can flag a fully received camera too.
                # Preserve each independently verified continuous track for review.
                if meta["mode"] == "V":
                    try:
                        recover_prefix(folder, meta, c)
                    except Exception as exc:
                        meta["errors"][c] = (
                            meta["errors"].get(c, "时间轴异常")
                            + "。片段校验失败 · "
                            + str(exc)
                        )
                return
            try:
                meta["files"][c] = package(
                    folder,
                    c,
                    meta["mode"],
                    meta["start_us"],
                    stats["rows"],
                    meta.get("profile", "4k20"),
                    meta.get("codec", "hevc"),
                )
            except Exception as exc:
                meta["errors"][c] = str(exc)

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(work, meta["cameras"]))
        ok = (
            not meta["errors"]
            and not stats["flagged_rows"]
            and len(meta["files"]) == len(meta["cameras"])
        )
        meta["state"] = "complete" if ok else "review"
    except Exception as exc:
        meta["errors"]["archive"] = str(exc)
        meta["state"] = "review"
    save_json(folder / "manifest.json", meta)
    if meta["state"] == "complete" and not keep_raw and meta["mode"] == "V":
        for c in meta["cameras"]:
            (
                folder
                / "spool"
                / (c + (".h264" if meta.get("codec") == "h264" else ".hevc"))
            ).unlink(missing_ok=True)
    return meta


class Peer:
    def __init__(self, s, addr):
        self.s = s
        self.addr = addr
        self.f = s.makefile("rb")
        self.s.settimeout(15)
        hello = self.line("HELLO")
        self.id = cid(hello[0])
        self.pro = "PRO9" in hello[1:]
        self.rejoin = "LINK9" in hello[1:]
        self.join_token = hello[2] if len(hello) == 3 and hello[1] == "JOIN9" else None
        self.link = None
        self.yuv = "YUV420" in hello[1:]
        self.modern = "AC3" in hello[1:]
        self.thermal = "THERM1" in hello[1:]
        self.native = "NATIVE5" in hello[1:]
        self.standby = "SLEEP6" in hello[1:]
        self.raw = "RAW10" in hello[1:]
        self.ddr = "DDR7" in hello[1:]
        self.max_rate = 80 if "MAX80" in hello[1:] else 65
        self.capacity = 0
        self.store = "STORE7" in hello[1:]
        self.used = 0
        self.on_fill = None
        self.avc1440 = "AVC1440" in hello[1:]
        self.profiles = (
            [k for k in PROFILES if k in hello[1:]] if self.modern else ["4k20"]
        )

    def send(self, msg):
        self.s.sendall((msg + "\n").encode("ascii"))

    def line(self, tag=None):
        b = self.f.readline(256)
        check(b.endswith(b"\n"), "连接中断或报文过长")
        a = b.decode("ascii").split()
        check(a and (tag is None or a[0] == tag), "相机响应异常 " + str(a[:2]))
        return a[1:] if tag else a

    def close(self):
        if self.link:
            self.link.close()
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()
        self.f.close()

    def collect(self, folder, meta):
        mode = meta["mode"]
        start = meta["start_us"]
        n = 0
        last = -1
        raw_meta = {}
        buffered = mode == "V" and self.ddr
        if buffered:
            self.s.settimeout(45)
        src = (
            folder
            / "spool"
            / (
                self.id
                + (
                    ".h264"
                    if mode == "V" and meta.get("codec") == "h264"
                    else SOURCE_EXT[mode]
                )
            )
        )
        with (
            src.open("xb") as f,
            (folder / "timing" / (self.id + ".csv")).open("x", newline="") as log,
            storage.Writer(
                f,
                log,
                csv.writer(log),
                storage.budget(len(meta.get("cameras", []))) if mode == "V" else 0,
            ) as writer,
        ):
            self.writer = writer
            w = csv.writer(log)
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
            while True:
                a = self.line()
                if buffered and a[0] == "FILL":
                    check(
                        meta.get("transfer") == "store" and n == 0 and len(a) == 2,
                        "暂存状态异常",
                    )
                    used = int(a[1])
                    check(self.used <= used <= self.capacity, "暂存计数异常")
                    self.used = used
                    if self.on_fill:
                        self.on_fill(self, meta)
                    continue
                if mode == "R" and n == 0 and a[0] == "RAWMETA":
                    check(len(a) == 16, "RAW 元数据异常")
                    us, iso, r, g, b, light, *matrix = map(int, a[1:])
                    raw_meta = {
                        "exposure_us": us,
                        "iso": iso,
                        "wb": [r, g, b],
                        "illuminant": light,
                        "matrix": matrix,
                    }
                    a = self.line()
                if buffered and a[0] == "ERROR" and len(a) == 3:
                    meta["buffer_peak_bytes"][self.id] = int(a[2])
                    raise ValueError(
                        {
                            "buffer_full": "相机 DDR 缓冲已满",
                            "clock_expired": "对时失效超过容许时间",
                        }.get(a[1], "相机采集中断")
                        + " ("
                        + a[1]
                        + ")"
                    )
                if a[0] == "DONE":
                    if buffered:
                        check(
                            len(a) == 3 and 0 <= int(a[2]) <= self.capacity,
                            "缓冲统计异常",
                        )
                        meta["buffer_peak_bytes"][self.id] = int(a.pop())
                    check(len(a) == 2 and n == int(a[1]) and n > 0, "结束帧数不符")
                    break
                age = 0
                if buffered:
                    check(len(a) == 7, "缺少时间状态")
                    age = int(a.pop())
                    check(0 <= age <= 12001, "时间状态异常")
                check(
                    a[0] == "FRAME" and len(a) == (8 if mode in ("L", "R") else 6),
                    "相机采集失败",
                )
                seq, pts, t, rtt, size = map(int, a[1:6])
                check(
                    seq == n
                    and pts > last
                    and 0 <= rtt <= 5000
                    and 0 < size <= 16 * 1024 * 1024,
                    "帧序号、PTS、对时或长度异常",
                )
                check(mode == "V" or n == 0, "重复照片")
                if mode != "V" and self.standby:
                    check(t >= meta["requested_us"], "拒绝触发前的照片")
                if mode == "R":
                    stride = int(a[7])
                    check(
                        a[6] == "bggr10"
                        and 4800 <= stride <= 7680
                        and size == stride * 2160,
                        "RAW 布局异常",
                    )
                    save_json(
                        src.with_suffix(".json"),
                        dict(
                            format=a[6],
                            stride=stride,
                            width=3840,
                            height=2160,
                            bit_depth=10,
                            utc_us=t,
                            **raw_meta,
                        ),
                    )
                if mode == "L":
                    check(
                        size == YUV_BYTES
                        and a[6] in ("nv12", "nv21")
                        and a[7] in ("bt601", "bt709", "bt2020", "unknown"),
                        "不支持的 ISP 帧",
                    )
                    save_json(
                        src.with_suffix(".json"),
                        {
                            "format": a[6],
                            "matrix": a[7],
                            "width": 3840,
                            "height": 2160,
                            "stride": 3840,
                            "bit_depth": 8,
                        },
                    )
                b = self.f.read(size)
                check(len(b) == size, "帧未传完")
                if mode == "P":
                    check(
                        b.startswith(b"\xff\xd8") and b.endswith(b"\xff\xd9"),
                        "JPEG 不完整",
                    )
                writer.put(
                    b,
                    [
                        n,
                        pts,
                        t,
                        rtt,
                        tc(start + frame_us(n, meta["fps"]), meta["fps"]),
                        0,
                        size,
                        age,
                    ],
                )
                self.latest = (n, t, rtt, age, pts)
                if not hasattr(self, "recent"):
                    self.recent = {}
                self.recent[n] = (t, rtt, age, pts)
                if n >= 256:
                    self.recent.pop(n - 256, None)
                n += 1
                last = pts
        return n


class Master:
    def __init__(self, bind="127.0.0.1", port=9860, beacon=False):
        self.clock = Clock()
        self.lock = threading.RLock()
        self.waiting = {}
        self.active = {}
        self.closed = False
        self.silenced = False
        self.phase = "idle"
        self.error = ""
        self.folder = None
        self.beacon = beacon
        self.tcp = socket.socket()
        self.tcp.bind((bind, port))
        self.tcp.listen(80)
        self.port = self.tcp.getsockname()[1]
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.udp.bind((bind, self.port))
        except OSError:
            self.tcp.close()
            self.udp.close()
            raise
        for fn in [self.accept, self.sync, self.beacons]:
            threading.Thread(target=fn, daemon=True).start()

    def accept(self):
        def join(s, addr):
            try:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                p = Peer(s, addr)
                with self.lock:
                    if p.join_token:
                        active = self.active.get(p.id)
                        if (
                            not active
                            or not active.link
                            or not active.link.join(p, p.join_token)
                        ):
                            p.close()
                        return
                    if self.closed or p.id in self.waiting or p.id in self.active:
                        p.close()
                    else:
                        self.waiting[p.id] = p
            except Exception:
                s.close()

        while not self.closed:
            try:
                s, addr = self.tcp.accept()
            except OSError:
                return
            threading.Thread(target=join, args=(s, addr[0]), daemon=True).start()

    def sync(self):
        while not self.closed:
            try:
                data, addr = self.udp.recvfrom(128)
                b = self.clock.now()
                if not self.silenced and re.fullmatch(rb"TIME [0-9]{1,20}", data):
                    self.udp.sendto(data + f" {b} {self.clock.now()}".encode(), addr)
            except OSError:
                if self.closed:
                    return

    def beacons(self):
        seq = 0
        while not self.closed:
            with self.lock:
                targets = (
                    {
                        p.addr
                        for p in [*self.waiting.values(), *self.active.values()]
                        if not p.modern
                    }
                    if self.beacon and not self.silenced
                    else set()
                )
            for addr in targets:
                try:
                    self.udp.sendto(
                        struct.pack(
                            ">4sBBHIIQ", b"GSYN", 1, 0, 0, seq, PERIOD, self.clock.now()
                        ),
                        (addr, 9765),
                    )
                except OSError:
                    pass
            seq = (seq + 1) & 0xFFFFFFFF
            time.sleep(0.1)

    def status(self):
        import select

        with self.lock:
            for c, p in list(self.waiting.items()):
                if select.select([p.s], [], [], 0)[0]:
                    p.close()
                    self.waiting.pop(c)
            return self.phase, sorted(self.waiting), sorted(self.active), self.error

    def arm(
        self,
        root,
        project,
        cameras,
        mode,
        rate=40000,
        keep_raw=False,
        profile="4k20",
        transfer="stream",
        burst=None,
        gop=1,
    ):
        project = component(project)
        cams = sorted(cid(c) for c in cameras)
        check(
            1 <= len(cams) <= 64 and len(set(cams)) == len(cams), "相机数或编号不正确"
        )
        check(mode in ("P", "V", "L", "R") and 4000 <= rate <= 80000, "模式或码率错误")
        tool("ffmpeg")
        tool("ffprobe")
        root = Path(root).resolve()
        root.mkdir(parents=True, exist_ok=True)
        check(shutil.disk_usage(root).free > 512 * 1024**2, "剩余空间不足 512 MiB")
        with self.lock:
            check(
                self.phase == "idle" and all(c in self.waiting for c in cams),
                "设备未全部连接或正在采集",
            )
            check(transfer in ("stream", "store"), "录像传输方式无效")
            if mode == "V":
                check(
                    all(rate <= self.waiting[c].max_rate * 1000 for c in cams),
                    "部分机位不支持该码率",
                )
            else:
                rate = min(rate, 65000)
            if mode == "V" and transfer == "store":
                check(
                    all(self.waiting[c].store and self.waiting[c].ddr for c in cams),
                    "暂存模式需要全部机位支持 DDR 暂存",
                )
            if mode == "R":
                check(all(self.waiting[c].raw for c in cams), "机位不支持传感器 RAW")
                check(
                    shutil.disk_usage(root).free > len(cams) * 42000000 + 64 * 1024**2,
                    "RAW 保存空间不足",
                )
            if mode == "L":
                check(
                    all(self.waiting[c].yuv for c in cams),
                    "所选相机需要运行支持 YUV 的 arraycam 0.2",
                )
                check(
                    shutil.disk_usage(root).free
                    > len(cams) * (YUV_BYTES + 26_000_000) + 64 * 1024**2,
                    "空间不足以保存 YUV 和 PNG",
                )
            modern = all(self.waiting[c].modern for c in cams)
            if mode != "V":
                profile = "4k25" if modern else "4k20"
            check(
                profile in PROFILES
                and all(profile in self.waiting[c].profiles for c in cams),
                "所选机位未全部支持此录像模式",
            )
            codecs = {
                "h264"
                if profile == "4k26avc"
                or (profile == "1440p60" and self.waiting[c].avc1440)
                else "hevc"
                for c in cams
            }
            check(len(codecs) == 1, "所选相机的编码版本不一致")
            width, height, fps = PROFILES[profile]
            self.active = {c: self.waiting.pop(c) for c in cams}
            self.phase = "arming"
            self.error = ""
            self.root = root / project
            self.keep_raw = keep_raw
            self.meta = {
                "project": project,
                "mode": mode,
                "cameras": cams,
                "addresses": {c: p.addr for c, p in self.active.items()},
                "clock": "PC UTC anchored to monotonic",
                "profile": profile,
                "codec": codecs.pop() if mode == "V" else None,
                "fps": fps,
                "width": width,
                "height": height,
                "center_crop": profile in ("1440p60", "1080p60"),
                "kbps": rate if mode == "V" else None,
                "transfer": transfer if mode == "V" else None,
                "buffer_bytes": {},
                "buffer_peak_bytes": {},
                "photo_source": {
                    "R": "vi_sensor_bayer10",
                    "P": "isp_full_resolution_single_jpeg",
                    "L": "isp_full_resolution_yuv",
                }.get(mode),
                "jpeg_quality": 97 if mode == "P" else None,
                "phase_beacon_requested": self.beacon and not modern,
                "errors": {},
                "files": {},
                "counts": {},
                "end_us": None,
            }
            peers = list(self.active.values())
        try:
            from .rejoin import Link

            if burst:
                check(mode == "R" and all(p.pro for p in peers), "连拍需要 0.9")
            if mode == "V":
                check(
                    gop in (1, 2, 3, 4) and (gop == 1 or all(p.pro for p in peers)),
                    "关键帧间隔不支持",
                )
                self.meta["gop_seconds"] = gop
            for p in peers:
                if mode == "V" and p.rejoin:
                    p.link = Link(p)
                p.send(
                    f"ARM {mode} {rate}"
                    + (f" {profile}" if p.modern else "")
                    + (" DDR7" if mode == "V" and p.ddr else "")
                    + (" STORE7" if mode == "V" and transfer == "store" else "")
                    + (f" BURST {burst[0]} {burst[1]}" if burst else "")
                    + (f" GOP {gop}" if mode == "V" and p.pro else "")
                    + (f" LINK9 {p.link.token}" if p.link else "")
                )
                if p.link:
                    p.link.start()
            with ThreadPoolExecutor(max_workers=len(peers)) as pool:
                answers = list(pool.map(lambda p: p.line("READY"), peers))
                for p, a in zip(peers, answers):
                    if mode == "V" and p.ddr:
                        check(
                            len(a) == 2 and 0 < int(a[1]) <= 448 * 1024**2,
                            "相机未确认 DDR 缓冲",
                        )
                        p.capacity = int(a[1])
                        if transfer == "store":
                            check(
                                p.capacity >= 32 * 1024**2,
                                "可用 DDR 不足 32 MiB，请取消后选择实时拉流",
                            )
                            p.on_fill = self.monitor_fill
                        self.meta["buffer_bytes"][p.id] = p.capacity
                self.meta["ready_pts_us"] = {
                    p.id: int(a[0]) for p, a in zip(peers, answers) if p.modern and a
                }
            with self.lock:
                self.phase = "ready"
        except Exception as e:
            self.reset(str(e))
            raise

    def start(self):
        with self.lock:
            check(self.phase == "ready", "请先预备")
            now = self.clock.now()
            m = self.meta
            name = (
                time.strftime("%Y%m%d_%H%M%S", time.gmtime(now // 1000000))
                + "Z_"
                + m["mode"]
                + "_"
                + uuid.uuid4().hex[:8]
            )
            folder = self.folder = self.root / name
            for sub in ["spool", "timing"]:
                (folder / sub).mkdir(parents=True, exist_ok=False)
            trigger = self.clock.now()
            # The still window starts at the click, so the first subsequent
            # exposure can qualify. Video uses a future UTC frame boundary.
            m.update(
                state="receiving",
                requested_us=trigger,
                start_us=trigger + 500000 // m["fps"]
                if m["mode"] != "V"
                else aligned_start(
                    trigger + 100000, m["fps"], list(m["ready_pts_us"].values())
                ),
            )
            m["start_timecode_utc"] = tc(m["start_us"], m["fps"])
            m["take"] = name
            self.phase = "shooting" if m["mode"] != "V" else "recording"
            peers = list(self.active.values())
            for p in peers:
                p.writer = None
                try:
                    p.send("GO " + str(m["start_us"]))
                except OSError as e:
                    m["errors"][p.id] = str(e)
                    p.close()
            m["dispatch_us"] = self.clock.now() - trigger
            try:
                save_json(folder / "manifest.json", m)
            except Exception as e:
                self.reset(str(e))
                raise
            threading.Thread(
                target=self.finish, args=(folder, m, peers), daemon=True
            ).start()
            if m["mode"] == "V":
                threading.Thread(
                    target=storage.guard, args=(self, folder, m, peers), daemon=True
                ).start()
            return folder

    def monitor_stream(self, peer, queued):
        # Keep room for the next diagnostic sample and the common STOP command.
        with self.lock:
            if (
                self.phase != "recording"
                or self.active.get(peer.id) is not peer
                or self.meta.get("transfer") != "stream"
                or not peer.capacity
            ):
                return
            peer.used = max(0, queued)
            if peer.used * 100 >= peer.capacity * 70:
                self.meta["stream_stop"] = peer.id
                self.error = peer.id + " 回传积压达到 70%，已请求整组停录以保留素材"
                self.stop()

    def monitor_fill(self, peer, meta):
        with self.lock:
            if self.phase != "recording" or self.meta is not meta:
                return
            if peer.used * 100 >= peer.capacity * 85:
                meta["capacity_stop"] = peer.id
                self.error = peer.id + " 暂存达到 85%，已请求整组停录并上传"
                self.stop()

    def stop(self):
        with self.lock:
            check(self.phase == "recording", "没有正在录制的项目")
            self.phase = "draining"
            m = self.meta
            ahead = self.clock.now() + 200000 - m["start_us"]
            frames = max(1, (ahead * m["fps"] + 999999) // 1000000)
            m["end_us"] = m["start_us"] + frame_us(frames, m["fps"])
            for p in self.active.values():
                try:
                    p.send("STOP " + str(m["end_us"]))
                except OSError as e:
                    m["errors"].setdefault(p.id, str(e))
            save_json(self.folder / "manifest.json", m)

    def finish(self, folder, m, peers):
        def collect(p):
            try:
                m["counts"][p.id] = p.collect(folder, m)
            except Exception as e:
                with self.lock:
                    m["errors"][p.id] = str(e)
                    if self.phase == "recording":
                        self.error = (
                            f"{p.id} 录像接收中断，其他机位继续录制。停止后请核对素材。"
                        )
            finally:
                p.close()

        try:
            with ThreadPoolExecutor(max_workers=len(peers)) as pool:
                list(pool.map(collect, peers))
            with self.lock:
                self.phase = "packing"
            m["reconnects"] = {p.id: p.link.retries for p in peers if p.link}
            if m["mode"] == "V":
                m["pc_queue_peak_bytes"] = {
                    p.id: p.writer.peak for p in peers if getattr(p, "writer", None)
                }
            finalize(folder, m, self.keep_raw)
            self.reset(
                m["errors"].get("thermal", "") + "，已停止整组，请核对拍摄组"
                if "thermal" in m["errors"]
                else m["disk_stop"] + "，整组提前停录并归档"
                if m.get("disk_stop") and m["state"] == "complete"
                else m["stream_stop"]
                + " 回传积压达到 70%，整组已停止并归档，请检查网速或降低码率"
                if m.get("stream_stop") and m["state"] == "complete"
                else m["capacity_stop"] + " 暂存达到 85%，整组已停止并归档"
                if m.get("capacity_stop") and m["state"] == "complete"
                else ""
                if m["state"] == "complete"
                else "需检查 manifest.json 和 alignment.csv"
            )
        except Exception as e:
            self.reset(str(e))

    def reset(self, error=""):
        with self.lock:
            for p in self.active.values():
                p.close()
            self.active = {}
            self.phase = "idle"
            self.error = error

    def close(self):
        with self.lock:
            self.closed = True
            for p in [*self.active.values(), *self.waiting.values()]:
                p.close()
            self.tcp.close()
            self.udp.close()
