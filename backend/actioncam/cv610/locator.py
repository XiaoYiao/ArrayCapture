"""Locate one physical port with bounded, read-only preview traffic."""

import threading
import time

from . import snap, native


class Locator:
    def __init__(
        self,
        bind,
        cam,
        ip,
        owner,
        pulse,
        finished,
        direct=False,
        burst=False,
        renew=None,
    ):
        self.burst, self.renew = burst, renew
        self.direct = direct
        self.bind, self.cam, self.ip, self.owner = bind, cam, ip, owner
        self.pulse, self.finished = pulse, finished
        self.stop = threading.Event()
        self.deadline = time.monotonic() + 7
        self.frames = self.total = 0
        self.error = ""
        self.on = False
        self.thread = threading.Thread(target=self.run, daemon=True)

    def state(self):
        return dict(
            id=self.cam,
            ip=self.ip,
            pulse=self.pulse,
            on=self.on,
            frames=self.frames,
            bytes=self.total,
            error=self.error,
        )

    def run(self):
        try:
            # Validate the identity again before starting any recurring traffic.
            if self.direct:
                native.exposure(self.bind, self.ip, self.cam)
            elif snap.identify(self.bind, self.ip)["id"] != self.cam:
                raise ValueError("机位身份已变化，请重新查询")
            start = time.monotonic()
            renew_at = start + 135
            while not self.stop.is_set() and time.monotonic() < self.deadline:
                now = time.monotonic()
                if self.renew and now >= renew_at:
                    self.renew()
                    renew_at = now + 135
                t = (now - start) % 2.0
                self.on = not self.pulse or (
                    t < 0.35 or 0.55 <= t < 0.90 if self.burst else t < 1.15
                )
                if self.on:
                    data = (
                        native.identify_burst(self.bind, self.ip, self.cam)
                        if self.burst
                        else native.preview(self.bind, self.ip, self.cam)
                        if self.direct
                        else snap.preview(self.ip, False)
                    )
                    self.total += len(data)
                    self.frames += 1
                self.stop.wait(
                    max(
                        0.02,
                        ((0.045 if self.burst else 0.125) if self.on else 0.04)
                        - (time.monotonic() - now),
                    )
                )
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.finished(self)
