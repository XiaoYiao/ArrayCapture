"""Optional 40-camera loopback test. Uses real HEVC media and synthetic timing."""

import os
import re
import select
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.actioncam.cv610 import api
from backend.actioncam.cv610 import capture as c
from backend.actioncam.cv610.standalone import app


def wait_until(fn, limit=120):
    until = time.monotonic() + limit
    while not fn():
        if time.monotonic() > until:
            raise TimeoutError(str(fn))
        time.sleep(0.02)


def media(path):
    ff = c.tool("ffmpeg")
    c.run(
        [
            ff,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=3840x2160:rate=20",
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(path / "frame.jpg"),
        ]
    )
    c.run(
        [
            ff,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=3840x2160:rate=20",
            "-frames:v",
            "20",
            "-c:v",
            "libx265",
            "-preset",
            "ultrafast",
            "-x265-params",
            "aud=1:bframes=0:keyint=20:pools=4:frame-threads=2:log-level=error",
            "-b:v",
            "40M",
            "-f",
            "hevc",
            str(path / "frames.hevc"),
        ]
    )
    b = (path / "frames.hevc").read_bytes()
    cuts = [m.start() for m in re.finditer(b"\x00\x00\x00?\x01\x46\x01", b)] + [len(b)]
    assert len(cuts) == 21 and cuts[0] == 0, cuts
    return (path / "frame.jpg").read_bytes(), [b[i:j] for i, j in zip(cuts, cuts[1:])]


def mock(master, index, mode, jpg, frames, fault):
    addr = ("127.0.0.1", master.port)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
        u.settimeout(3)
        u.sendto(b"TIME 123456", addr)
        a = u.recv(128).split()
        assert a[:2] == [b"TIME", b"123456"] and int(a[3]) >= int(a[2])
    with socket.create_connection(addr, timeout=12) as s:
        s.sendall(f"HELLO cam{index:02d} YUV420\n".encode())
        f = s.makefile("rb", buffering=0)
        assert f.readline().split()[:2] == [b"ARM", mode.encode()]
        s.sendall(b"READY\n")
        cmd = f.readline().split()
        assert cmd[0] == b"GO"
        start = int(cmd[1])
        end = 0
        seq = 0
        i = 0
        while True:
            target = start + i * 50000
            if mode == "V" and not end and select.select([s], [], [], 0)[0]:
                cmd = f.readline().split()
                assert cmd[0] == b"STOP"
                end = int(cmd[1])
            if end and target >= end:
                break
            time.sleep(max(0, (target - master.clock.now()) / 1e6))
            if fault == "drop" and index == 0 and i == 2:
                i += 1
                continue
            stamp = target + index * 100
            if fault == "late" and index == 0:
                stamp += 50000
            if fault == "boundary":
                stamp = target + (-24999 if index == 0 else 24999)
            data = jpg if mode == "P" else frames[i % len(frames)]
            suffix = ""
            if mode == "L":
                fmt = "nv12" if index % 2 else "nv21"
                uv = bytes([102, 240] if index % 2 else [240, 102])
                data = bytes([63]) * (3840 * 2160) + uv * (1920 * 1080)
                suffix = f" {fmt} bt709"
            s.sendall(
                f"FRAME {seq} {1000000 + i * 50000} {stamp} 400 {len(data)}{suffix}\n".encode()
            )
            if fault == "disconnect" and index == 0:
                s.sendall(data[:123])
                return
            s.sendall(data)
            seq += 1
            i += 1
            if mode != "V":
                break
        s.sendall(f"DONE {seq}\n".encode())


@pytest.mark.skipif(
    os.getenv("CV610_MEDIA_TEST") != "1",
    reason="Set CV610_MEDIA_TEST=1 for 40 simulated peers and 4K FFmpeg",
)
def test_array_media(tmp_path, monkeypatch):
    svc = api.Service(tmp_path)
    monkeypatch.setattr(api, "service", svc)
    jpg, frames = media(tmp_path)
    prefix = "/api/v2/cv610/"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with TestClient(app, headers={"X-Action-Console": "1"}) as client:

        def post(path, data=None):
            r = client.post(prefix + path, json=data)
            assert r.status_code == 200, r.text
            return r.json()

        post(
            "settings",
            dict(
                bind="127.0.0.1",
                targets=[],
                folder=str(tmp_path / "素材"),
                project="测试项目 甲",
                port=port,
                beacon=False,
            ),
        )
        post("array/listen")
        m = svc.master
        for mode, fault, count in [
            ("P", "", 40),
            ("L", "", 40),
            ("V", "", 40),
            ("P", "late", 2),
            ("V", "drop", 2),
        ]:
            with ThreadPoolExecutor(max_workers=count) as pool:
                jobs = [
                    pool.submit(mock, m, i, mode, jpg, frames, fault)
                    for i in range(count)
                ]
                try:
                    wait_until(lambda count=count: len(m.status()[1]) == count, 12)
                    post("array/arm", dict(ids=m.status()[1], mode=mode))
                    wait_until(lambda: not svc.task, 20)
                    assert m.phase == "ready", svc.message
                    post("array/go")
                    if mode == "V":
                        time.sleep(0.95)
                        post("array/stop")
                    for j in jobs:
                        j.result(timeout=15)
                    wait_until(lambda: m.phase == "idle", 180)
                except BaseException:
                    m.close()
                    raise
            g = client.get(prefix + "state").json()["groups"][0]
            base = "groups/" + g["key"] + "/"
            meta = client.get(prefix + base + "file/manifest").json()
            print(mode, count, fault, g["state"], meta.get("timing"), flush=True)
            assert g["state"] == ("review" if fault else "complete"), meta["errors"]
            if fault:
                continue
            folder = Path(g["path"])
            assert len(g["files"]) == count and g["spread"] == 3900
            for record in meta["files"].values():
                assert c.digest(folder / record["path"]) == record["sha256"]
            assert client.get(prefix + base + "file/cam00").status_code == 200
            if mode == "L":
                from PIL import Image

                for record in meta["files"].values():
                    raw = folder / record["source"]
                    assert (
                        raw.stat().st_size == 12441600
                        and c.digest(raw) == record["source_sha256"]
                    )
                    with Image.open(folder / record["path"]) as im:
                        assert im.size == (3840, 2160)
                        red, green, blue = im.getpixel((140, 340))
                        assert red > 245 and green < 6 and blue < 6
            if mode == "V":
                assert client.get(prefix + base + "file/alignment").status_code == 200
                video = folder / "videos/cam00.mov"
                c.run(
                    [
                        c.tool("ffmpeg"),
                        "-v",
                        "error",
                        "-xerror",
                        "-i",
                        str(video),
                        "-map",
                        "0:v:0",
                        "-f",
                        "null",
                        "-",
                    ]
                )
                assert any(s.get("codec_tag_string") == "tmcd" for s in c.probe(video))
                post(base + "export", dict(step=20, count=1))
                wait_until(lambda: not svc.task, 180)
                assert (
                    len(list(folder.glob("frames_*/frame_000000/images/*.png")))
                    == count
                ), svc.message
        post("array/close")
