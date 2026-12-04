"""Poll only identified peers. Protection runs on each board, even offline."""

import secrets
import socket
import threading
import time

PORT = 9861
STALE = 5.0
STATES = ("normal", "warning", "cooling", "fault")


def decode(packet, nonce, expected):
    tag, echo, camera, value, state, peak = packet.decode("ascii").split()
    t, n, high = map(int, (value, state, peak))
    if tag != "THERM" or echo != nonce or camera != expected or not 0 <= n < 4:
        raise ValueError("温度响应不匹配")
    if (t == -999) != (n == 3) or (t != -999 and not -400 <= t <= 1250):
        raise ValueError("温度超出量程")
    if high < t or (high != -999 and not -400 <= high <= 1250):
        raise ValueError("最高温度无效")
    return dict(
        state=STATES[n],
        c=None if t == -999 else t / 10,
        peak=None if high == -999 else high / 10,
    )


class Monitor:
    # All state below except the event is protected by the owning Service lock.
    def __init__(self, service):
        self.service = service
        self.done = threading.Event()
        self.started = False
        self.samples = {}

    def start(self):
        if not self.started:
            self.started = True
            threading.Thread(target=self.run, daemon=True).start()

    def get(self, camera, ip):
        item = self.samples.get((camera, ip))
        if item is None or time.monotonic() - item[0] > STALE:
            return None
        return item[1]

    def round(self):
        s = self.service
        with s.lock:
            if s.locator or self.done.is_set():
                return
            targets = {k: r["ip"] for k, r in s.devices.items()}
            if s.master:
                with s.master.lock:
                    targets.update(
                        {
                            k: p.addr
                            for k, p in {**s.master.waiting, **s.master.active}.items()
                            if p.thermal
                        }
                    )
            bind = s.cfg.bind
        if not targets:
            return
        # One short-lived query per camera, no unsolicited traffic on the LAN.
        pending = {ip: (k, secrets.token_hex(8)) for k, ip in targets.items()}
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind((bind, 0))
            for ip, (_, token) in pending.items():
                with s.lock:
                    if s.locator or self.done.is_set():
                        return
                    sock.sendto(("THERM " + token).encode(), (ip, PORT))
            end = time.monotonic() + 0.32
            while pending and time.monotonic() < end:
                sock.settimeout(max(0.001, end - time.monotonic()))
                try:
                    packet, (ip, port) = sock.recvfrom(256)
                except TimeoutError:
                    break
                if port != PORT or ip not in pending:
                    continue
                k, token = pending[ip]
                try:
                    reading = decode(packet, token, k)
                except ValueError:
                    continue
                with s.lock:
                    self.samples[k, ip] = (time.monotonic(), reading)
                del pending[ip]

    def run(self):
        s = self.service
        while not self.done.is_set():
            try:
                self.round()
            except OSError:
                pass  # Missing replies become stale and block protected takes.
            with s.lock:
                if s.master and not s.locator and not self.done.is_set():
                    with s.master.lock:
                        m = s.master
                        if m.phase in ("ready", "recording"):
                            for k, p in list(m.active.items()):
                                if not p.thermal:
                                    continue
                                r = self.get(k, p.addr)
                                if r and r["c"] is not None:
                                    peaks = m.meta.setdefault("peak_soc_c", {})
                                    peaks[k] = max(peaks.get(k, -999), r["c"])
                                if r and r["state"] in ("normal", "warning"):
                                    continue
                                reason = (
                                    "温度通信超时"
                                    if not r
                                    else "温度读取异常"
                                    if r["state"] == "fault"
                                    else f"过热保护，当前 {r['c']:.1f} °C"
                                )
                                message = f"{k} {reason}"
                                if m.phase == "ready":
                                    m.reset(message + "，已取消预备")
                                else:
                                    m.meta["errors"]["thermal"] = message
                                    m.meta["thermal_stop"] = {
                                        "camera": k,
                                        "reading": r,
                                        "utc_us": m.clock.now(),
                                    }
                                    m.error = message + "，正在停止整组并归档"
                                    try:
                                        m.stop()
                                    except (OSError, ValueError) as exc:
                                        m.error = message + "，归档异常 " + str(exc)
                                break
            self.done.wait(0.48)
