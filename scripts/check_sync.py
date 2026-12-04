"""Read-only multi-camera timing audit. Uses the Python standard library."""

import argparse
import csv
import json
import re
import time
from collections import Counter
from contextlib import ExitStack
from itertools import zip_longest
from pathlib import Path


def label(index, fps):
    sec, frame = divmod(index, fps)
    return time.strftime("%H:%M:%S", time.gmtime(sec)) + f":{frame:02d}"


def audit(folder, limit_us=50000):
    m = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    cams = m["cameras"]
    if (
        not isinstance(cams, list)
        or len(cams) < 2
        or len(set(cams)) != len(cams)
        or not all(re.fullmatch(r"[a-z0-9_-]{1,32}", k) for k in cams)
    ):
        raise ValueError("需要至少两个不同的 ArrayCapture 机位")
    fps = int(m["fps"])
    if not 1 <= fps <= 120 or limit_us <= 0 or m["mode"] not in ("P", "L", "R", "V"):
        raise ValueError("无效的模式、帧率或阈值")
    start = int(m["start_us"])
    first = (start * fps + 500000) // 1000000
    expected = (
        ((int(m["end_us"]) - start) * fps + 500000) // 1000000
        if m["mode"] == "V"
        else 1
    )
    if expected < 1:
        raise ValueError("无有效计划帧")
    counts = [0] * len(cams)
    prev = [None] * len(cams)
    flags = Counter()
    spreads = []
    margin = bad = total = 0
    with ExitStack() as stack:
        tables = []
        for k in cams:
            path = folder / "timing" / (k + ".csv")
            if not path.resolve().is_relative_to(folder.resolve()):
                raise ValueError("时间表越界")
            tables.append(
                csv.DictReader(
                    stack.enter_context(path.open(encoding="utf8", newline=""))
                )
            )
        for i, rows in enumerate(zip_longest(*tables)):
            total += 1
            issues = set()
            stamps = []
            lo = []
            hi = []
            nominal = start + (i * 1000000 + fps // 2) // fps
            if i >= expected:
                issues.add("extra")
            for j, r in enumerate(rows):
                if r is None:
                    issues.add("missing")
                    continue
                counts[j] += 1
                pts, utc, rtt, held = (
                    int(r[x])
                    for x in ("device_pts_us", "utc_us", "rtt_us", "holdover_ms")
                )
                if min(pts, utc, rtt, held) < 0:
                    raise ValueError("无效的时间值")
                if int(r["seq"]) != i:
                    issues.add("sequence")
                if r["nominal_tc"] != label(first + i, fps):
                    issues.add("timecode")
                if prev[j] is not None and not 500000 < (pts - prev[j]) * fps < 1500000:
                    issues.add("cadence")
                prev[j] = pts
                if held:
                    issues.add("holdover")
                if not -500000 <= (utc - nominal) * fps < 500000:
                    issues.add("off_grid")
                stamps.append(utc)
                lo.append(utc - (rtt + 1) // 2)
                hi.append(utc + (rtt + 1) // 2)
            if len(stamps) == len(cams) and "sequence" not in issues:
                delta = max(stamps) - min(stamps)
                bound = max(hi) - min(lo)
                spreads.append(delta)
                margin = max(margin, bound)
                if delta >= limit_us:
                    issues.add("spread")
                if bound >= limit_us:
                    issues.add("network_margin")
            if issues:
                bad += 1
            flags.update(issues)
    absent = max(0, expected - total)
    if absent:
        flags["missing"] += absent
        bad += absent
    manifest_ok = (
        m.get("state") == "complete"
        and not m.get("errors")
        and m.get("start_timecode_utc") == label(first, fps)
        and m.get("counts") == dict(zip(cams, counts))
    )
    spreads.sort()
    return {
        "status": "pass" if manifest_ok and not bad and spreads else "review",
        "manifest_ok": manifest_ok,
        "expected": expected,
        "received": sorted(counts),
        "common_rows": len(spreads),
        "flagged_rows": bad,
        "issues": dict(flags),
        "limit_us": limit_us,
        "p95_us": spreads[(95 * len(spreads) - 1) // 100] if spreads else None,
        "max_us": max(spreads, default=None),
        "max_with_half_rtt_us": margin if spreads else None,
        "optical_test": False,
    }


def main():
    parser = argparse.ArgumentParser(
        description="逐帧复核 ArrayCapture 多机时间表，不改动素材"
    )
    parser.add_argument("folder", type=Path, help="含 manifest.json 的拍摄组目录")
    parser.add_argument(
        "--limit-us", type=int, default=50000, help="严格小于该微秒数，默认 50000"
    )
    args = parser.parse_args()
    try:
        result = audit(args.folder, args.limit_us)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, csv.Error) as e:
        parser.error(f"读取或校验失败 ({type(e).__name__})，请核对清单和时间表")
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
