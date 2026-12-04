import csv
import json

import pytest

from scripts.check_sync import audit


def sample(root, change=None, cut=0, review=False):
    folder = root / "timing"
    folder.mkdir()
    m = {
        "cameras": ["left", "right"],
        "fps": 25,
        "mode": "V",
        "start_us": 86399960000,
        "end_us": 86400040000,
        "state": "review" if review else "complete",
        "start_timecode_utc": "23:59:59:24",
        "counts": {"left": 2, "right": 2 - cut},
    }
    (root / "manifest.json").write_text(json.dumps(m))
    for cam in m["cameras"]:
        rows = []
        for i, tc in enumerate(["23:59:59:24", "00:00:00:00"]):
            r = {
                "seq": i,
                "device_pts_us": 200000 + 40000 * i,
                "utc_us": m["start_us"] + 40000 * i + (1000 if cam == "right" else 0),
                "rtt_us": 400,
                "nominal_tc": tc,
                "holdover_ms": 0,
            }
            if change and cam == "right" and i == 1:
                r.update(change)
            rows.append(r)
        with (folder / (cam + ".csv")).open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows[: m["counts"][cam]])


def test_midnight_and_strict_limit(tmp_path):
    sample(tmp_path)
    r = audit(tmp_path)
    assert (
        r["status"] == "pass"
        and r["max_us"] == 1000
        and r["max_with_half_rtt_us"] == 1400
    )
    assert not r["optical_test"] and "left" not in json.dumps(r)
    assert audit(tmp_path, 1400)["issues"] == {"network_margin": 2}
    assert audit(tmp_path, 1000)["issues"]["spread"] == 2


@pytest.mark.parametrize(
    ("change", "issue"),
    [
        ({"seq": 2}, "sequence"),
        ({"nominal_tc": "bad"}, "timecode"),
        ({"device_pts_us": 300000}, "cadence"),
        ({"holdover_ms": 10}, "holdover"),
        ({"utc_us": 86400030000}, "off_grid"),
    ],
)
def test_detects_bad_row(tmp_path, change, issue):
    sample(tmp_path, change)
    r = audit(tmp_path)
    assert r["status"] == "review" and r["issues"][issue] == 1


def test_truncated_tail(tmp_path):
    sample(tmp_path, cut=1)
    r = audit(tmp_path)
    assert (
        r["status"] == "review"
        and r["common_rows"] == 1
        and r["issues"] == {"missing": 1}
    )


def test_manifest_review_is_preserved(tmp_path):
    sample(tmp_path, review=True)
    assert audit(tmp_path)["status"] == "review"


def test_reject_path(tmp_path):
    sample(tmp_path)
    f = tmp_path / "manifest.json"
    f.write_text(f.read_text().replace("left", "../left"))
    with pytest.raises(ValueError):
        audit(tmp_path)
