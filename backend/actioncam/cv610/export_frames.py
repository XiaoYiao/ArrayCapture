"""Export an audited MOV take into frame_000000/images/<camera>.png groups."""

import argparse
import csv
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .capture import check, cid, digest, run, save_json, tool


def export(folder, step=1, first=0, count=0):
    folder = Path(folder).resolve()
    m = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    check(
        m["state"] == "complete"
        and m["mode"] == "V"
        and not m["timing"]["flagged_rows"],
        "只导出通过时间检查的录像",
    )
    total = m["timing"]["rows"]
    check(step >= 1 and 0 <= first < total and count >= 0, "帧范围无效")
    stop = min(total, first + count * step) if count else total
    indices = range(first, stop, step)
    final = folder / f"frames_{first:06d}_{indices[-1]:06d}_every_{step}"
    check(not final.exists(), "目标已存在，请勿覆盖原素材")
    cams = [cid(c) for c in m["cameras"]]
    work = Path(tempfile.mkdtemp(prefix=".export_", dir=folder))
    print(
        "输出",
        len(indices),
        "组，共",
        len(indices) * len(cams),
        "张 PNG。临时目录",
        work,
        flush=True,
    )
    for i in indices:
        (work / f"frame_{i:06d}" / "images").mkdir(parents=True)

    def one(c):
        src = folder / "videos" / (c + ".mov")
        check(digest(src) == m["files"][c]["sha256"], c + " 视频校验失败")
        tmp = work / ("tmp_" + c)
        tmp.mkdir()
        expr = f"select=between(n\\,{first}\\,{stop - 1})*not(mod(n-{first}\\,{step}))"
        run(
            [
                tool("ffmpeg"),
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-threads",
                "2",
                "-i",
                str(src),
                "-map",
                "0:v:0",
                "-vf",
                expr,
                "-vsync",
                "0",
                "-frames:v",
                str(len(indices)),
                "-threads",
                "2",
                "-start_number",
                "0",
                str(tmp / "%08d.png"),
            ]
        )
        for j, i in enumerate(indices):
            (tmp / f"{j:08d}.png").rename(
                work / f"frame_{i:06d}" / "images" / (c + ".png")
            )
        tmp.rmdir()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(one, cams))
    with (
        (folder / "alignment.csv").open(newline="") as src,
        (work / "frames.csv").open("w", newline="") as dst,
    ):
        reader = csv.DictReader(src)
        w = csv.DictWriter(dst, fieldnames=reader.fieldnames)
        w.writeheader()
        for row in reader:
            if int(row["frame"]) in indices:
                w.writerow(row)
    save_json(
        work / "source.json",
        dict(
            project=m["project"],
            take=m["take"],
            cameras=cams,
            first=first,
            step=step,
            count=len(indices),
            calibration_included=False,
        ),
    )
    work.rename(final)
    return final


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("take", type=Path)
    p.add_argument("--step", type=int, default=1)
    p.add_argument("--first", type=int, default=0)
    p.add_argument("--count", type=int, default=0)
    a = p.parse_args()
    print(export(a.take, a.step, a.first, a.count))
