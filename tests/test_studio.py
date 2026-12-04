import json
import socket
import time
import zlib
from types import SimpleNamespace
import cv2 as cv
import numpy as np
import pytest
from backend.actioncam.cv610 import equipment, vision
from backend.actioncam.cv610.capture import digest
from backend.actioncam.cv610.rejoin import Link


@pytest.mark.parametrize("pipeline", [False, True])
def test_replay_after_lost_ack(pipeline):
    a, b = socket.socketpair()
    p = SimpleNamespace(s=a, f=a.makefile("rb"), addr="127.0.0.1")
    link = Link(p)
    link.start()
    p.s.sendall(b"GO 1\n")

    def packet(offset, seen, data):
        return f"BLOCK {offset} {seen} {len(data)} {zlib.crc32(data)}\n".encode() + data

    first = packet(0, 0, b"first")
    pair = first + (packet(5, 0, b"more") if pipeline else b"")
    b.sendall(pair)
    assert p.f.read(5) == b"first"
    if pipeline:
        assert p.f.read(4) == b"more"
    b.close()
    a, b = socket.socketpair()
    b.settimeout(2)
    other = SimpleNamespace(s=a, f=a.makefile("rb"), addr=p.addr)
    assert not link.join(other, "wrong")
    assert link.join(other, link.token)
    b.sendall(pair)
    f = b.makefile("rb")
    assert f.readline() == b"ACK 5 0 5\n" and f.read(5) == b"GO 1\n"
    if pipeline:
        assert f.readline() == b"ACK 9 0 5\n" and f.read(5) == b"GO 1\n"
    b.sendall(packet(9 if pipeline else 5, 5, b"next"))
    assert f.readline() == (b"ACK 13 5 0\n" if pipeline else b"ACK 9 5 0\n")
    assert p.s.recv(4) == b"next" and link.retries == 1
    link.close()
    p.f.close()
    p.s.close()
    f.close()
    b.close()


def test_diag_and_live_sync(tmp_path):
    import threading
    from types import SimpleNamespace as NS

    a = NS(recent={0: (1000, 100, 0, 0), 1: (41000, 100, 0, 40000)}, link=None)
    b = NS(recent={0: (2200, 100, 0, 0), 1: (42500, 100, 1, 80000)}, link=None)
    m = NS(
        lock=threading.Lock(),
        phase="recording",
        active={"a": a, "b": b},
        meta={"fps": 25},
    )
    s = NS(
        data=tmp_path,
        diag_lock=threading.Lock(),
        master=m,
        cfg=NS(folder=tmp_path),
        diagnostics={},
        reboots={},
        advanced={},
        presets={},
    )
    equipment.log(s, dict(at=100, boot="test"))
    assert json.loads((tmp_path / "diagnostics/events.jsonl").read_text())["at"] == 100
    x = equipment.overview(s)["sync"]
    assert (x["maximum"], x["margin"], x["held"], x["gaps"]) == (1500, 1600, 1, 1)


def test_synthetic_calibration_and_export(tmp_path):
    # Render a metric board at varied tilts with a fixed 6 cm baseline.
    pattern = cv.imdecode(np.frombuffer(vision.pattern(), np.uint8), 0)[
        150:-150, 150:-150
    ]
    K = np.array([[950.0, 0, 640], [0, 955, 480], [0, 0, 1]])
    obj = np.float32([[0, 0, 0], [0.21, 0, 0], [0.21, 0.30, 0], [0, 0.30, 0]])
    src = np.float32([[0, 0], [2099, 0], [2099, 2999], [0, 2999]])
    groups = []
    for i in range(9):
        root = tmp_path / str(i)
        (root / "timing").mkdir(parents=True)
        m = dict(
            cameras=["left", "right"],
            files={},
            width=1280,
            height=960,
            profile="4k25",
            mode="P",
            state="complete",
            take=str(i),
            timing={"rows": 1, "flagged_rows": 0},
        )
        for j, k in enumerate(m["cameras"]):
            r = np.array([0.31 * (i % 3 - 1), 0.29 * (i // 3 - 1), 0.07 * (i - 4)])
            t = np.array(
                [
                    -0.08 + 0.12 * (i % 3 - 1) - 0.06 * j,
                    -0.14 + 0.05 * (i // 3 - 1),
                    0.61 + 0.03 * (i % 2),
                ]
            )
            xy = cv.projectPoints(obj, r, t, K, None)[0].reshape(-1, 2)
            frame = cv.warpPerspective(
                pattern,
                cv.getPerspectiveTransform(src, xy),
                (1280, 960),
                borderValue=240,
            )
            p = root / (k + ".png")
            vision.write(p, frame)
            m["files"][k] = dict(path=p.name, sha256=digest(p))
            (root / "timing" / (k + ".csv")).write_text(
                "seq,utc_us,device_pts_us,nominal_tc\n0,1234,1200,00:00:00:00\n"
            )
        groups.append((root, m))
    cal = vision.calibrate(groups, 30, tmp_path / "full.json")
    assert abs(cal["cameras"]["right"]["world_to_camera"][0][3] + 0.06) < 0.015
    import threading

    dst = vision.dataset(*groups[0], cal, 1, 0, 1, threading.Event())
    assert len(json.loads((dst / "transforms.json").read_text())["frames"]) == 2
    assert (dst / "frame_0000000/sparse/0/images.txt").read_text().count(".png") == 2
    with pytest.raises(ValueError):
        vision.calibrate(groups[:2], 30, tmp_path / "bad.json")


def test_stream_guard_only_stops_current_live_take():
    import threading
    from backend.actioncam.cv610 import capture

    master_type = capture.Master
    calls = []
    p = SimpleNamespace(id="a", capacity=100)
    m = SimpleNamespace(
        lock=threading.RLock(),
        active={"a": p},
        phase="recording",
        meta={"transfer": "store"},
        stop=lambda: calls.append(1),
    )
    master_type.monitor_stream(m, p, 99)
    m.meta["transfer"] = "stream"
    master_type.monitor_stream(m, SimpleNamespace(id="a"), 100)
    master_type.monitor_stream(m, p, 69)
    assert not calls and p.used == 69
    master_type.monitor_stream(m, p, 70)
    assert calls == [1] and m.meta["stream_stop"] == "a"


def test_slow_disk_order_and_stop(tmp_path, monkeypatch):
    import csv, threading
    from backend.actioncam.cv610 import storage

    release = threading.Event()
    original = storage.Writer.write

    def slow(self, data, row):
        assert release.wait(3)
        original(self, data, row)

    monkeypatch.setattr(storage.Writer, "write", slow)
    with (
        (tmp_path / "v").open("wb") as data,
        (tmp_path / "t").open("w", newline="") as log,
    ):
        with storage.Writer(data, log, csv.writer(log), 10) as w:
            p = SimpleNamespace(id="one", writer=w, capacity=10)
            try:
                w.put(b"abc", [0, 0, 0, 0, 0, None])
                w.put(b"defg", [1, 0, 0, 0, 0, None])
                assert "70%" in storage.pressure([p], 10**10, 1)
            finally:
                release.set()
    assert (tmp_path / "v").read_bytes() == b"abcdefg"
    assert (tmp_path / "t").read_text().splitlines()[-1].endswith(",3")
    assert not storage.pressure([p], 10**10, 1)
    assert "空间" in storage.pressure([p], 10, 1)


def test_full_disk_propagates(tmp_path, monkeypatch):
    import csv
    from backend.actioncam.cv610 import storage

    def full(*args):
        raise OSError("disk full")

    monkeypatch.setattr(storage.Writer, "write", full)
    with (tmp_path / "v").open("wb") as data, (tmp_path / "t").open("w") as log:
        with pytest.raises(OSError, match="disk full"):
            with storage.Writer(data, log, csv.writer(log), 128) as w:
                w.put(b"abc", [0, 0, 0, 0, 0, None])
