"""Documented SNAP v1 protocol. Only user-selected, individually addressed cameras."""

import hashlib
import http.client
import io
import ipaddress
import socket
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

from .capture import check, save_json

TRIGGER = struct.Struct("!4sBBHIIHBB12x")
STATUS = struct.Struct("!4sB6s4s16sBI")
BEACON_PORT = 9765
LEGACY_PERIOD = 50400
PORT = 9760
ISP_PORT = 9762
PREVIEW_PORTS = (8081, 8080)
MAX_IMAGE = 16 * 1024 * 1024
RANGES = {
    "exp_time_us": (100, 100000),
    **{k: (256, 1048576) for k in ("a_gain", "d_gain", "ispd_gain")},
    **{k: (64, 4096) for k in ("r_gain", "gr_gain", "gb_gain", "b_gain")},
}


def address(value):
    ip = ipaddress.IPv4Address(value)
    check(
        (ip.is_private or ip.is_loopback)
        and not (
            ip.is_multicast or ip.is_unspecified or ip.is_reserved or ip.is_link_local
        ),
        "请输入相机所在局域网的单机 IPv4 地址",
    )
    return str(ip)


def packet(op, seq=0, port=0):
    return TRIGGER.pack(b"SNAP", 1, op, int(op == 1), seq, 0, port, 0, int(op == 1))


def identify(bind, ip):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((bind, 0))
        s.connect((address(ip), PORT))
        s.settimeout(0.45)
        for _ in range(3):
            s.send(packet(2))
            try:
                data = s.recv(256)
            except socket.timeout:
                continue
            check(len(data) == STATUS.size, "状态包长度不符")
            magic, ver, mac, _, fw, busy, seq = STATUS.unpack(data)
            check((magic, ver) == (b"SNST", 1), "设备没有返回 SNAP v1 状态")
            return dict(
                id="cam_" + mac[-3:].hex(),
                ip=ip,
                mac=mac.hex(":"),
                firmware=fw.split(b"\0")[0].decode("ascii", "replace"),
                busy=bool(busy),
                seq=seq,
                checked=int(time.time()),
            )
    raise ValueError("未收到相机状态")


def jpeg(data):
    check(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"), "JPEG 不完整")
    with Image.open(io.BytesIO(data)) as im:
        check(
            im.format == "JPEG" and im.width * im.height <= 20000000,
            "图像格式或尺寸异常",
        )
        im.load()
        return im.size


def preview(ip, full=False, fresh=False):
    errors = []
    for port in PREVIEW_PORTS[-1:] if full else PREVIEW_PORTS:
        conn = http.client.HTTPConnection(address(ip), port, timeout=4.3)
        try:
            conn.request("GET", "/snap.jpg?next=1" if fresh else "/snap.jpg")
            response = conn.getresponse()
            check(response.status == 200, "相机未提供预览")
            data = response.read(MAX_IMAGE + 1)
            check(len(data) <= MAX_IMAGE, "预览过大")
            jpeg(data)
            return data
        except (OSError, ValueError, http.client.HTTPException) as exc:
            errors.append(str(exc))
        finally:
            conn.close()
    raise ValueError("预览失败 " + " / ".join(errors))


def isp(ip, command):
    with socket.create_connection((address(ip), ISP_PORT), timeout=2) as s:
        s.sendall((command + "\n").encode("ascii"))
        with s.makefile("rb") as f:
            reply = f.readline(1024).decode("ascii", "replace").strip()
    check(reply.startswith("OK"), reply or "无 ISP 回应")
    return reply[2:].strip()


def apply_isp(ip, values, auto):
    if auto:
        check(not values, "自动模式不能同时指定参数")
        args = "auto"
    else:
        check(bool(values), "至少填写一项参数")
        for key, val in values.items():
            check(
                key in RANGES
                and type(val) is int
                and RANGES[key][0] <= val <= RANGES[key][1],
                "参数超出范围 " + key,
            )
        args = " ".join(f"{k}={v}" for k, v in values.items())
    isp(ip, "SETISP " + args)
    actual = isp(ip, "GETISP")
    check(
        actual == "auto" if auto else set(args.split()) <= set(actual.split()),
        "配置回读不符 " + actual,
    )
    return actual


class Receiver(ThreadingHTTPServer):
    # The upload listener is active only for this take, on the chosen LAN NIC.
    daemon_threads = False
    request_queue_size = 64


class Upload(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        take = self.server.take
        self.connection.settimeout(12)
        try:
            cam = "cam_" + self.headers.get("X-Cam-Id", "").lower()
            check(
                self.path == "/upload"
                and take["addresses"].get(cam) == self.client_address[0],
                "机位不符",
            )
            check(self.headers.get("X-Seq") == str(take["seq"]), "拍摄序号不符")
            n = int(self.headers.get("Content-Length", "0"))
            check(0 < n <= MAX_IMAGE, "图像长度异常")
            data = self.rfile.read(n)
            check(len(data) == n, "回传中断")
            width, height = jpeg(data)
            record = dict(
                path=f"images/{cam}.jpg",
                bytes=n,
                width=width,
                height=height,
                sha256=hashlib.sha256(data).hexdigest(),
            )
            for k in ("Wait-Ms", "Lag-Us", "Sync", "Sync-Err-Us", "Frame-Host-Us"):
                if "X-" + k in self.headers:
                    record[k] = int(self.headers["X-" + k])
            with self.server.guard:
                if cam not in take["files"]:
                    path = self.server.folder / record["path"]
                    tmp = path.with_suffix(".part")
                    tmp.write_bytes(data)
                    tmp.replace(path)
                    take["files"][cam] = record
                    self.server.events[cam].set()
        except (ValueError, OSError, TypeError):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


class PhaseClock:
    """Opt-in legacy GSYN, addressed only to explicitly selected cameras."""

    def __init__(self, bind, rows):
        self.ids = [r["id"] for r in rows]
        self.targets = [r["ip"] for r in rows]
        self.paused = threading.Event()
        self.stop = threading.Event()
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind((bind, 0))
        self.error = ""
        self.thread = threading.Thread(target=self.send, daemon=True)
        self.thread.start()

    def send(self):
        seq = 0
        while not self.stop.is_set():
            for ip in self.targets:
                if self.paused.is_set():
                    break
                try:
                    packet = struct.pack(
                        ">4sBBHIIQ",
                        b"GSYN",
                        1,
                        0,
                        0,
                        seq,
                        LEGACY_PERIOD,
                        time.perf_counter_ns() // 1000,
                    )
                    self.socket.sendto(packet, (ip, BEACON_PORT))
                except OSError as e:
                    self.error = str(e)
            seq = (seq + 1) & 0xFFFFFFFF
            self.stop.wait(0.1)

    def close(self):
        self.stop.set()
        self.thread.join(1)
        self.socket.close()


def shoot(bind, rows, folder, meta, upload_port=9761):
    """One capture sequence. Retries only fetch cached media, never reshoot."""

    def verify(row):
        current = identify(bind, row["ip"])
        check(
            current["mac"] == row["mac"] and not current["busy"],
            row["ip"] + " 身份变化或忙碌",
        )
        return current

    with ThreadPoolExecutor(max_workers=min(40, len(rows))) as pool:
        current = list(pool.map(verify, rows))
    seq = max(int(time.time() * 4) & 0x7FFFFFFF, max(r["seq"] for r in current) + 1)
    check(seq <= 0xFFFFFFFF, "相机序号已达上限")
    meta.update(
        seq=seq, state="receiving", firmware={r["id"]: r["firmware"] for r in current}
    )
    (folder / "images").mkdir()
    save_json(folder / "manifest.json", meta)
    with (
        Receiver((bind, upload_port), Upload) as server,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s,
    ):
        s.bind((bind, 0))
        server.take, server.folder, server.guard = meta, folder, threading.Lock()
        server.events = {r["id"]: threading.Event() for r in rows}
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            capture = packet(1, seq, port)
            if meta.get("phase_requested"):
                delay = (
                    LEGACY_PERIOD // 2 - time.perf_counter_ns() // 1000
                ) % LEGACY_PERIOD
                time.sleep(delay / 1e6)
            t = time.perf_counter_ns()
            for row in rows:
                s.sendto(capture, (row["ip"], PORT))
            meta["dispatch_us"] = (time.perf_counter_ns() - t) // 1000

            def fetch(row):
                cam, ip = row["id"], row["ip"]
                target = (ip, PORT)
                try:
                    for _ in range(3):
                        s.sendto(packet(3, seq, port), target)
                        if server.events[cam].wait(4):
                            return
                    meta["errors"][cam] = "未收到本轮照片，未重复触发"
                except OSError as exc:
                    meta["errors"][cam] = str(exc)

            # Each camera processes FETCH after its previous CAPTURE completes.
            time.sleep(0.12)
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(fetch, rows))
        finally:
            server.shutdown()
    for cam in meta["files"]:
        meta["errors"].pop(cam, None)
    files = list(meta["files"].values())
    meta["state"] = (
        "complete" if len(files) == len(rows) and not meta["errors"] else "review"
    )
    if meta.get("phase_requested"):
        for cam, rec in meta["files"].items():
            if rec.get("Sync") != 2 or rec.get("Frame-Host-Us", 0) <= 0:
                meta["errors"][cam] = "已保存照片，相机未报告有效锁相时间"
                meta["state"] = "review"
    if len(files) > 1 and all(
        x.get("Sync") == 2 and x.get("Frame-Host-Us", 0) > 0 for x in files
    ):
        times = [x["Frame-Host-Us"] for x in files]
        meta["reported_spread_us"] = max(times) - min(times)
        if meta["reported_spread_us"] >= 50000:
            meta["state"] = "review"
    save_json(folder / "manifest.json", meta)
