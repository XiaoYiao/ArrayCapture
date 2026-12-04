"""Offline tests. All transport fixtures bind to loopback and ephemeral ports."""

import http.client
import io
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.actioncam.cv610 import api, capture, snap
from backend.actioncam.cv610 import thermal
from backend.actioncam.cv610.standalone import app

PREFIX = "/api/v2/cv610/"
HEAD = {"X-Action-Console": "1"}
CAM = "cam_000001"


def wait(fn, timeout=10):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if fn():
            return
        time.sleep(0.03)
    raise AssertionError("timed out")


def freeport():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def jpg(size=(120, 80)):
    b = io.BytesIO()
    Image.new("RGB", size, (55, 120, 92)).save(b, "JPEG")
    return b.getvalue()


@contextmanager
def simulated_snap():
    image = jpg()
    events = []

    class Preview(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path in ("/snap.jpg", "/snap.jpg?next=1")
            self.send_response(200)
            self.send_header("Content-Length", str(len(image)))
            self.end_headers()
            self.wfile.write(image)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Preview)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    udp.settimeout(0.2)
    isp = socket.socket()
    isp.bind(("127.0.0.1", 0))
    isp.listen()
    isp.settimeout(0.2)
    stop = threading.Event()

    def params():
        config = "auto"
        while not stop.is_set():
            try:
                conn, _ = isp.accept()
            except socket.timeout:
                continue
            with conn:
                line = conn.makefile("rb").readline().decode().strip()
                events.append(line)
                if line.startswith("SETISP "):
                    config = line[7:]
                conn.sendall(
                    (
                        "OK "
                        + ("exp_time_us=6000" if line == "GETISPLIVE" else config)
                        + "\n"
                    ).encode()
                )

    def handle():
        cached = 0
        while not stop.is_set():
            try:
                payload, addr = udp.recvfrom(128)
            except socket.timeout:
                continue
            magic, v, op, flags, seq, _ip, port, _, nxt = snap.TRIGGER.unpack(payload)
            assert magic == b"SNAP" and v == 1
            events.append(op)
            if op == 2:
                udp.sendto(
                    snap.STATUS.pack(
                        b"SNST",
                        1,
                        bytes.fromhex("020000000001"),
                        socket.inet_aton("127.0.0.1"),
                        b"snap1.7",
                        0,
                        cached,
                    ),
                    addr,
                )
            elif op == 1:
                assert flags == 1 and nxt == 1
                cached = seq
            elif op == 3:
                assert seq == cached
                for value, status in [(seq - 1, 400), (seq, 200)]:
                    h = http.client.HTTPConnection(addr[0], port, timeout=3)
                    h.request(
                        "POST",
                        "/upload",
                        image,
                        {"X-Cam-Id": "000001", "X-Seq": str(value)},
                    )
                    assert h.getresponse().status == status
                    h.close()

    threads = [
        threading.Thread(target=f, daemon=True)
        for f in [server.serve_forever, params, handle]
    ]
    for t in threads:
        t.start()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(snap, "PORT", udp.getsockname()[1])
        mp.setattr(snap, "ISP_PORT", isp.getsockname()[1])
        mp.setattr(snap, "PREVIEW_PORTS", (server.server_port,))
        try:
            yield events
        finally:
            stop.set()
            server.shutdown()
            for t in threads:
                t.join(2)
            udp.close()
            isp.close()
            server.server_close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    svc = api.Service(tmp_path / "state")
    monkeypatch.setattr(api, "service", svc)
    with TestClient(app, headers=HEAD) as c:
        r = c.post(
            PREFIX + "settings",
            json=dict(
                bind="127.0.0.1",
                targets=["127.0.0.1"],
                folder=str(tmp_path / "shots"),
                project="中文组",
                beacon=False,
                port=freeport(),
                upload_port=freeport(),
                aliases={CAM: "左一"},
            ),
        )
        assert r.status_code == 200, r.text
        yield c
    svc.close()


def test_local_only(client):
    assert (
        client.post(
            PREFIX + "discover", headers={"Origin": "https://example.org"}
        ).status_code
        == 403
    )
    assert (
        client.post(PREFIX + "discover", headers={"X-Action-Console": ""}).status_code
        == 403
    )
    assert client.get(PREFIX + "preview/unknown").status_code == 404
    assert client.post(PREFIX + "array/go").status_code == 409
    assert (
        client.post(PREFIX + "snap", json={"ids": [CAM], "mode": "V"}).status_code
        == 400
    )
    assert (
        client.post(
            PREFIX + "settings",
            json={**api.service.cfg.model_dump(), "project": "../outside"},
        ).status_code
        == 409
    )


def test_legacy_flow(client):
    with simulated_snap() as events:

        def task(path, body=None):
            r = client.post(PREFIX + path, json=body)
            assert r.status_code == 200, r.text
            wait(lambda: not api.service.task)
            return client.get(PREFIX + "state").json()

        state = task("discover")
        assert state["devices"][0]["id"] == CAM and events == [2]
        assert client.get(PREFIX + "preview/" + CAM).content == jpg()
        assert task("isp", dict(ids=[CAM]))["isp"][CAM]["live"] == "exp_time_us=6000"
        assert (
            client.post(PREFIX + "isp", json=dict(ids=[CAM], action="auto")).status_code
            == 409
        )
        assert (
            task(
                "isp",
                dict(
                    ids=[CAM],
                    action="set",
                    values={"exp_time_us": 6200},
                    confirmed=True,
                ),
            )["isp"][CAM]["config"]
            == "exp_time_us=6200"
        )
        state = task("snap", dict(ids=[CAM]))
        group = state["groups"][0]
        assert group["state"] == "complete" and group["aliases"][CAM] == "左一", state
        assert events.count(1) == 1 and events.count(3) == 1
        base = PREFIX + "groups/" + group["key"] + "/file/"
        assert client.get(base + CAM).content == jpg()
        assert client.get(base + "manifest").json()["files"][CAM]["width"] == 120
        assert client.get(base + "unregistered").status_code == 404
        assert api.Service(api.service.data).groups()[0]["title"] == "中文组"


def test_array_photo(client, monkeypatch):
    # Exercise transport and state sequencing independently of FFmpeg availability.
    monkeypatch.setattr(capture, "tool", lambda name: name)
    monkeypatch.setattr(
        capture, "probe", lambda p: [dict(codec_name="mjpeg", width=3840, height=2160)]
    )
    monkeypatch.setattr(capture, "run", lambda cmd: None)

    def post(op, body=None):
        r = client.post(PREFIX + "array/" + op, json=body)
        assert r.status_code == 200, r.text

    post("listen")
    m = api.service.master
    data = jpg((3840, 2160))

    def camera():
        with socket.create_connection(("127.0.0.1", m.port), timeout=5) as s:
            f = s.makefile("rb")
            s.sendall(b"HELLO cam_000001\n")
            assert f.readline() == b"ARM P 40000\n"
            s.sendall(b"READY\n")
            start = int(f.readline().split()[1])
            s.sendall(
                f"FRAME 0 500000 {start} 180 {len(data)}\n".encode()
                + data
                + b"DONE 1\n"
            )

    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(camera)
        wait(lambda: m.status()[1] == [CAM])
        post("arm", dict(ids=[CAM], mode="P"))
        wait(lambda: m.phase == "ready" and not api.service.task)
        assert client.post(PREFIX + "array/close").status_code == 409
        post("go")
        job.result(timeout=5)
        wait(lambda: m.phase == "idle")
        assert api.service.groups()[0]["state"] == "complete"
    post("close")


def test_legacy_clock_is_opt_in(client, monkeypatch):
    import struct

    with simulated_snap(), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.settimeout(2)
        monkeypatch.setattr(snap, "BEACON_PORT", listener.getsockname()[1])
        client.post(PREFIX + "discover")
        wait(lambda: not api.service.task)
        assert client.post(PREFIX + "legacy-clock", json={"ids": [CAM]}).json()[
            "legacy_targets"
        ] == [CAM]
        fields = struct.unpack(">4sBBHIIQ", listener.recv(128))
        assert fields[:2] == (b"GSYN", 1) and fields[-2] == 50400
        assert client.post(PREFIX + "array/listen").status_code == 409
        assert client.post(PREFIX + "snap", json={"ids": [CAM]}).status_code == 200
        wait(lambda: not api.service.task)
        # This simulator has no valid lock report. Keep the JPEG and flag timing.
        g = api.service.groups()[0]
        assert g["state"] == "review" and g["files"] == [CAM]
        assert client.post(PREFIX + "legacy-clock").json()["legacy_targets"] == []


def test_high_speed_timebase():
    # Never accumulate rounded microseconds across a long 60 fps take.
    for fps in (20, 25, 60):
        for i in (0, 1, 2, 3, 59, 60, 3600 * fps - 1, 86400 * fps):
            assert capture.frame_index(capture.frame_us(i, fps), fps) == i
        assert (
            capture.tc(capture.frame_us(86400 * fps - 1, fps), fps)
            == f"23:59:59:{fps - 1:02d}"
        )
        assert capture.tc(capture.frame_us(86400 * fps, fps), fps) == "00:00:00:00"
    t = capture.aligned_start(1000000, 25, [39900, 40100])
    assert abs(t - 1000000) <= 1
    clock = capture.Clock()
    assert abs(clock.now() - time.time_ns() // 1000) < 100000
    assert len({clock.now() for _ in range(1000)}) > 1


def test_temperature_identity_limits_and_expiry(client):
    def parse(fields):
        return thermal.decode(
            ("THERM token " + CAM + " " + fields).encode(), "token", CAM
        )

    assert parse("704 0 811") == dict(state="normal", c=70.4, peak=81.1)
    assert parse("804 1 811")["state"] == "warning"
    assert parse("742 2 901")["state"] == "cooling"
    assert parse("-999 3 901")["c"] is None
    for bad in ("1260 2 1260", "-999 0 901", "901 2 100", "704 9 704"):
        with pytest.raises(ValueError):
            parse(bad)
    with pytest.raises(ValueError):
        thermal.decode(b"THERM old cam_000001 700 0 700", "new", CAM)
    monitor = api.service.temperatures
    key = (CAM, "127.0.0.1")
    monitor.samples[key] = (time.monotonic(), parse("701 0 710"))
    assert monitor.get(*key)["c"] == 70.1
    assert monitor.get(CAM, "127.0.0.2") is None
    monitor.samples[key] = (time.monotonic() - 10, parse("701 0 710"))
    assert monitor.get(*key) is None


def test_temperature_silent_during_locate(client, monkeypatch):
    svc = api.service
    svc.devices[CAM] = dict(id=CAM, ip="127.0.0.1")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.settimeout(0.15)
        monkeypatch.setattr(thermal, "PORT", listener.getsockname()[1])
        svc.locator = object()
        try:
            svc.temperatures.round()
            with pytest.raises(socket.timeout):
                listener.recv(128)
        finally:
            svc.locator = None
        thread = threading.Thread(target=svc.temperatures.round)
        thread.start()
        query, source = listener.recvfrom(128)
        listener.sendto(query + b" cam_000001 805 1 810", source)
        thread.join(2)
        assert svc.temperatures.get(CAM, "127.0.0.1")["state"] == "warning"


def test_monitor_refresh(client):
    with simulated_snap():
        client.post(PREFIX + "discover")
        wait(lambda: not api.service.task)
        response = client.get(PREFIX + "preview/" + CAM + "?fresh=true")
        assert response.content == jpg() and response.headers["x-frame-digest"]
        assert (
            client.post(
                PREFIX + "settings",
                json={**api.service.cfg.model_dump(), "profile": "1440p60"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                PREFIX + "settings",
                json={**api.service.cfg.model_dump(), "profile": "4k40"},
            ).status_code
            == 422
        )


@pytest.mark.parametrize("missing", [False, True])
def test_one_thermal_fault_stops_the_whole_take(client, monkeypatch, tmp_path, missing):
    from types import SimpleNamespace

    svc = api.service
    svc.master = m = capture.Master("127.0.0.1", 0)
    sent = [[], []]
    for i, camera in enumerate([CAM, "cam_000002"]):
        peer = SimpleNamespace(
            addr=f"127.0.0.{i + 1}",
            thermal=True,
            send=sent[i].append,
            close=lambda: None,
        )
        m.active[camera] = peer
        if not (missing and i):
            reading = (
                dict(state="normal", c=70, peak=70)
                if not i
                else dict(state="cooling", c=91, peak=91)
            )
            svc.temperatures.samples[camera, peer.addr] = (time.monotonic(), reading)
    m.folder = tmp_path
    m.meta = dict(fps=60, start_us=m.clock.now() - 1000000, errors={})
    m.phase = "recording"
    monkeypatch.setattr(svc.temperatures, "round", lambda: None)
    svc.temperatures.start()
    wait(lambda: len(sent[1]) == 1)
    with m.lock:
        assert sent[0] == sent[1] == ["STOP " + str(m.meta["end_us"])]
        assert m.phase == "draining" and "thermal" in m.meta["errors"]
        assert m.meta["thermal_stop"]["camera"] == "cam_000002"


def test_locator_exclusive_lease(client):
    with simulated_snap() as events:
        client.post(PREFIX + "discover")
        wait(lambda: not api.service.task)
        assert client.post(PREFIX + "array/listen").status_code == 200
        body = dict(action="start", id=CAM, owner="panel1", pulse=False)
        assert client.post(PREFIX + "locate", json=body).status_code == 200
        wait(lambda: api.service.locator and api.service.locator.frames >= 2)
        assert api.service.master.silenced
        assert client.get(PREFIX + "preview/" + CAM).status_code == 409
        assert client.post(PREFIX + "snap", json={"ids": [CAM]}).status_code == 409
        assert client.post(PREFIX + "array/close").status_code == 409
        assert (
            client.post(
                PREFIX + "locate", json=dict(action="keep", owner="wrong")
            ).status_code
            == 409
        )
        assert (
            client.post(
                PREFIX + "locate", json=dict(action="keep", owner="panel1")
            ).status_code
            == 200
        )
        assert (
            client.post(PREFIX + "locate", json=dict(action="stop")).status_code == 200
        )
        wait(lambda: api.service.locator is None)
        assert not api.service.master.silenced
        assert client.get(PREFIX + "preview/" + CAM).status_code == 200
        assert 1 not in events
        client.post(PREFIX + "locate", json=body)
        api.service.locator.deadline = 0
        wait(lambda: api.service.locator is None)
        assert not api.service.master.silenced


def test_locator_quiets_second_camera_and_restores_beacon(client, monkeypatch):
    other = "cam_000002"
    hosts = {CAM: "127.0.0.1", other: "127.0.0.2"}
    rows = {k: dict(id=k, ip=ip, mac=k) for k, ip in hosts.items()}
    api.service.devices = rows
    reads = []
    monkeypatch.setattr(
        snap,
        "identify",
        lambda bind, ip: next(r for r in rows.values() if r["ip"] == ip),
    )
    monkeypatch.setattr(snap, "preview", lambda ip, *args: reads.append(ip) or jpg())
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        listener.bind((hosts[other], 0))
        listener.settimeout(2)
        monkeypatch.setattr(snap, "BEACON_PORT", listener.getsockname()[1])
        assert client.post(PREFIX + "legacy-clock", json={"ids": [other]}).is_success
        assert listener.recv(128).startswith(b"GSYN")
        body = dict(action="start", id=CAM, owner="panel", pulse=True)
        assert client.post(PREFIX + "locate", json=body).is_success
        wait(lambda: len(reads) >= 3)
        assert client.get(PREFIX + "preview/" + other).status_code == 409
        assert client.post(PREFIX + "discover").status_code == 409
        listener.setblocking(False)
        try:
            while listener.recv(128):
                pass  # Drain datagrams already queued before the pause.
        except BlockingIOError:
            pass
        listener.settimeout(0.35)
        with pytest.raises(socket.timeout):
            listener.recv(128)
        assert set(reads) == {hosts[CAM]}
        assert client.post(PREFIX + "locate", json={"action": "stop"}).is_success
        wait(lambda: api.service.locator is None)
        listener.settimeout(2)
        assert listener.recv(128).startswith(b"GSYN")
        assert client.get(PREFIX + "preview/" + other).is_success
        assert reads[-1] == hosts[other]
        assert client.post(PREFIX + "legacy-clock").is_success


def test_native_frame_boundaries():
    from backend.actioncam.cv610 import native

    frame = jpg()
    packet = len(frame).to_bytes(4, "big") + frame
    stream = io.BytesIO(packet * 2)
    assert native.frame(stream) == native.frame(stream) == frame
    for broken in (b"", b"\xff" * 4, packet[:-1], packet[:-1] + b"x"):
        with pytest.raises(ValueError):
            native.frame(io.BytesIO(broken))


def test_native_group_trim_and_locator(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend.actioncam.cv610 import native

    s = api.Service(tmp_path)
    other = "cam_000002"
    peers = {
        k: SimpleNamespace(native=True, addr=f"127.0.0.{i}")
        for i, k in enumerate((CAM, other), 1)
    }
    s.master = SimpleNamespace(
        lock=threading.RLock(), waiting=peers, active={}, phase="idle", silenced=False
    )
    calls = []
    fail = set()

    def read(bind, ip, key, pair=None):
        assert peers[key].addr == ip
        calls.append((key, pair))
        if key in fail:
            raise OSError("offline")
        return dict(zip(("us", "iso"), pair or (0, 0)))

    monkeypatch.setattr(native, "exposure", read)

    def send(ids, u=10000, i=400):
        s.set_exposure(api.Exposure(ids=ids, us=u, iso=i))
        wait(lambda: not s.task)

    send([CAM, other])
    assert sorted(calls) == sorted([(k, (10000, 400)) for k in peers])
    s.master.phase = "ready"
    send([CAM], 10100, 410)
    assert len(calls) == 3 and calls[-1] == (CAM, (10100, 410))
    assert s.readback(other, peers[other]) == dict(us=10000, iso=400)
    for args in (
        ([CAM, CAM],),
        ([CAM, "stale"],),
        ([CAM], 99, 100),
        ([CAM], 0, 99),
        ([CAM], 39841, 100),
        ([CAM], 0, 6401),
    ):
        with pytest.raises(ValueError):
            send(*args)
    s.master.phase = "recording"
    with pytest.raises(ValueError):
        send([CAM])
    assert len(calls) == 3
    s.master.phase = "idle"
    fail.add(other)
    send([CAM, other], 0, 0)
    assert "1/2" in s.message and s.exposure_errors[other] == "offline"
    assert s.readback(other, peers[other]) is None
    assert s.readback(CAM, peers[CAM]) == dict(us=0, iso=0)
    calls.clear()
    images = []
    monkeypatch.setattr(
        native, "preview", lambda bind, ip, k: images.append(k) or jpg()
    )
    s.locate(api.Locate(action="start", id=CAM, owner="panel"))
    try:
        wait(lambda: len(images) >= 2)
        assert s.master.silenced
        s.sample_exposure()
        with pytest.raises(ValueError):
            send([other])
        assert calls == [(CAM, None)] and set(images) == {CAM}
    finally:
        s.locate(api.Locate(action="stop"))
        wait(lambda: s.locator is None)
    assert not s.master.silenced
