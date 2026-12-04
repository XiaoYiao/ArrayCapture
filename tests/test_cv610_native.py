import io
import threading
from contextlib import contextmanager
from types import SimpleNamespace
import pytest
from backend.actioncam.cv610 import api, dng, native


def test_unpack_every_code_in_each_lane():
    pixels = [(i + j * 271) % 1024 for i in range(1024) for j in range(4)]
    packed = b"".join(
        sum(v << (10 * j) for j, v in enumerate(pixels[i : i + 4])).to_bytes(
            5, "little"
        )
        for i in range(0, len(pixels), 4)
    )
    assert dng.unpack(packed) == b"".join(x.to_bytes(2, "little") for x in pixels)
    with pytest.raises(ValueError):
        dng.unpack(packed[:-1])


def test_sleep_has_no_fake_measured_exposure(monkeypatch):
    @contextmanager
    def response(*args):
        yield io.BytesIO(b"SLEEP cam_000001 10000 400\n")

    monkeypatch.setattr(native, "connect", response)
    r = native.exposure("", "", "cam_000001", (10000, 400))
    assert r["sleeping"] and r["actual_us"] is None and r["actual_iso"] is None
    with pytest.raises(ValueError):
        native.exposure("", "", "cam_000001", (0, 0))
    with pytest.raises(ValueError):
        native.exposure("", "", "cam_000002")


def test_locator_quiet_renew_restore(tmp_path, monkeypatch):
    s = api.Service(tmp_path)
    calls = []

    def peer(k):
        return SimpleNamespace(
            native=True,
            standby=True,
            addr="127.0.0.1",
            send=lambda msg: calls.append((k, msg)),
        )

    a, b = "cam_000001", "cam_000002"
    s.master = SimpleNamespace(
        lock=threading.RLock(),
        waiting={a: peer(a), b: peer(b)},
        active={},
        phase="idle",
    )
    started = threading.Event()
    monkeypatch.setattr(native, "exposure", lambda *args: None)
    monkeypatch.setattr(
        native, "identify_burst", lambda *args: started.set() or bytes(65536)
    )
    monkeypatch.setattr(
        native, "preview", lambda *args: pytest.fail("locator must not wake imaging")
    )
    s.locate(api.Locate(action="start", id=a, owner="test", pulse=True))
    job = s.locator
    try:
        assert started.wait(2)
        job.renew()
    finally:
        job.stop.set()
        job.thread.join(2)
    assert not s.master.silenced and s.locator is None
    assert calls == [(b, "QUIET"), (b, "QUIET"), (b, "RESUME")]


def test_ddr_holdover_and_peak(tmp_path):
    import socket
    from backend.actioncam.cv610 import capture

    for sub in ("spool", "timing"):
        (tmp_path / sub).mkdir()
    a, b = socket.socketpair()
    with a, b:
        b.sendall(b"HELLO cam_000001 AC3 DDR7 1440p60\n")
        peer = capture.Peer(a, "127.0.0.1")
        peer.capacity = 64 * 1024**2
        meta = dict(
            mode="V",
            codec="h264",
            start_us=1000000,
            requested_us=900000,
            end_us=1033333,
            fps=60,
            cameras=[peer.id],
            buffer_peak_bytes={},
        )
        b.sendall(
            b"FRAME 0 10 1000000 400 3 0\nabcFRAME 1 16677 1016667 400 3 3051\ndefDONE 2 5000\n"
        )
        assert peer.collect(tmp_path, meta) == 2
        assert meta["buffer_peak_bytes"][peer.id] == 5000
        assert (tmp_path / "spool/cam_000001.h264").read_bytes() == b"abcdef"
        stats = capture.audit(tmp_path, meta)
        assert stats["flagged_rows"] == 1 and not stats["invalid_timeline"]
        assert (
            stats["holdover_frames"][peer.id] == 1
            and stats["max_holdover_ms"][peer.id] == 3051
        )
        assert "clock_holdover" in (tmp_path / "alignment.csv").read_text()
        peer.close()


@pytest.mark.parametrize(
    "gpu_result,expected",
    [("ok", "NVDEC"), ("error", "CPU"), ("short", "CPU"), ("missing_end", "CPU")],
)
def test_video_verifier_prefers_gpu_but_checks_count_and_completion(
    monkeypatch, tmp_path, gpu_result, expected
):
    from backend.actioncam.cv610 import capture

    calls = []

    def run(args, **kwargs):
        calls.append(args)
        gpu = "-hwaccel" in args
        if not gpu:
            assert args[args.index("-threads") + 1] == "4"
        result = gpu_result if gpu else "ok"
        progress = (
            b"frame=15\nprogress=continue\nframe="
            + (b"19" if result == "short" else b"20")
            + b"\n"
        )
        if result != "missing_end":
            progress += b"progress=end\n"
        return SimpleNamespace(
            returncode=int(result == "error"), stderr=b"", stdout=progress
        )

    monkeypatch.setattr(capture, "tool", lambda name: name)
    monkeypatch.setattr(capture.subprocess, "run", run)
    assert capture.verify_video(tmp_path / "capture.mov", 20) == expected
    assert "cuda" in calls[0] and len(calls) == (1 if expected == "NVDEC" else 2)


def test_video_verifier_rejects_errors_on_both_decoders(monkeypatch, tmp_path):
    from backend.actioncam.cv610 import capture

    monkeypatch.setattr(capture, "tool", lambda name: name)
    monkeypatch.setattr(
        capture.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0, stderr=b"damaged frame", stdout=b"frame=20\nprogress=end\n"
        ),
    )
    with pytest.raises(ValueError, match="damaged frame"):
        capture.verify_video(tmp_path / "capture.mov", 20)


def test_group_mismatch_keeps_received_camera_for_review(monkeypatch, tmp_path):
    from backend.actioncam.cv610 import capture

    meta = dict(
        end_us=100000,
        mode="V",
        cameras=["cam_a"],
        counts={"cam_a": 2},
        files={},
        errors={},
    )
    monkeypatch.setattr(
        capture, "audit", lambda *_: dict(invalid_timeline=["cam_a"], flagged_rows=1)
    )

    def recover(folder, m, cam):
        m["files"][cam] = {"partial": True}

    monkeypatch.setattr(capture, "recover_prefix", recover)
    capture.finalize(tmp_path, meta, False)
    assert meta["state"] == "review" and meta["files"]["cam_a"]["partial"]
