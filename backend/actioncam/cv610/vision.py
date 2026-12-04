"""Offline static-scene HDR, ChArUco calibration and time-indexed GS datasets."""

import csv
import math
import shutil
import uuid

import cv2 as cv
import numpy as np

from .capture import check, cid, digest, run, save_json, tool

cv.setNumThreads(3)


def write(path, image):
    ok, buf = cv.imencode(path.suffix, image)
    check(ok, "图像编码失败")
    path.parent.mkdir(parents=True, exist_ok=True)
    buf.tofile(path)


def image(path, linear=False, wb=None):
    if path.suffix.lower() == ".dng":
        import rawpy

        with rawpy.imread(str(path)) as r:
            return r.postprocess(
                use_camera_wb=wb is None,
                user_wb=wb,
                no_auto_bright=True,
                output_bps=16 if linear else 8,
                gamma=(1, 1) if linear else (2.222, 4.5),
                user_flip=0,
            )[:, :, ::-1].copy()
    im = cv.imdecode(np.fromfile(path, np.uint8), cv.IMREAD_COLOR)
    check(im is not None, "无法读取图像")
    return im


def hdr(shots, dest, k):
    # Triangular per-channel weights suppress clipped and near-black samples.
    import rawpy

    with rawpy.imread(str(shots[len(shots) // 2][0])) as mid:
        wb = list(mid.camera_whitebalance)
        if not wb[3]:
            wb[3] = wb[1]
    numer = denom = None
    for path, us in shots:
        x = image(path, True, wb).astype(np.float32) / 65535
        w = np.maximum(0.00001, 1 - np.abs(2 * x - 1))
        if numer is None:
            numer = np.zeros_like(x)
            denom = np.zeros_like(x)
        numer += x * (1e6 / us) * w
        denom += w
    radiance = numer / denom
    write(dest / (k + ".hdr"), radiance)
    x = radiance / max(float(np.percentile(radiance, 90)), 1e-6)
    write(dest / (k + ".png"), np.uint8(255 * np.power(x / (1 + x), 1 / 2.2)))


def board(mm):
    return cv.aruco.CharucoBoard(
        (7, 10),
        float(mm) / 1000,
        float(mm) * 0.72 / 1000,
        cv.aruco.getPredefinedDictionary(cv.aruco.DICT_5X5_100),
    )


def pattern():
    img = board(30).generateImage((2400, 3300), marginSize=150)
    return cv.imencode(".png", img)[1].tobytes()


def family(m):
    return m["profile"] if m["profile"] in ("1440p60", "1080p60") else "full"


def source(folder, m, k):
    f = m["files"][k]
    p = (folder / f["path"]).resolve()
    check(
        p.is_relative_to(folder.resolve()) and digest(p) == f["sha256"],
        k + " 素材路径或校验异常",
    )
    return p


def readview(folder, m, k):
    p = source(folder, m, k)
    if m["mode"] != "V":
        return image(p)
    cap = cv.VideoCapture(str(p))
    try:
        ok, im = cap.read()
        check(ok, "无法读取标定录像首帧")
        return im
    finally:
        cap.release()


def calibrate(groups, mm, dest):
    check(len(groups) >= 6, "至少选择 6 组不同角度的标定板画面，建议 12 组以上")
    kind = family(groups[0][1])
    target = board(mm)
    det = cv.aruco.CharucoDetector(target)
    views = {}
    dims = {}
    models = {}
    poses = {}
    quality = {}
    for i, (folder, m) in enumerate(groups):
        check(
            m["state"] == "complete" and family(m) == kind,
            "标定须使用同一视野且完整的拍摄组",
        )
        for k in m["cameras"]:
            gray = cv.cvtColor(readview(folder, m, k), cv.COLOR_BGR2GRAY)
            size = gray.shape[::-1]
            check(dims.setdefault(k, size) == size, "分辨率不一致")
            corners, ids, _, _ = det.detectBoard(gray)
            if ids is None or len(ids) < 9 or target.checkCharucoCornersCollinear(ids):
                continue
            xyz = target.getChessboardCorners()[ids.ravel()]
            views.setdefault(k, []).append((i, xyz, corners.reshape(-1, 2)))
    for k, size in dims.items():
        obs = views.get(k, [])
        check(
            len(obs) >= 6,
            f"{k} 仅 {len(obs)} 组有效，需至少 6 组。确保棋盘可见并改变角度",
        )
        rms, K, D, rv, tv = cv.calibrateCamera(
            [x for _, x, _ in obs],
            [y for _, _, y in obs],
            size,
            None,
            None,
            flags=cv.CALIB_FIX_K3,
        )
        check(
            np.isfinite(rms)
            and rms <= 3
            and 0 < K[0, 0] < 20 * size[0]
            and 0 < K[1, 1] < 20 * size[0]
            and np.isfinite(D).all(),
            k + " 重投影误差过大或参数异常，请重新采集",
        )
        models[k] = {
            "size": list(size),
            "K": K.tolist(),
            "D": D.flatten()[:4].tolist(),
            "rms": float(rms),
            "views": len(obs),
        }
        poses[k] = {}
        for (i, xyz, uv), r, t in zip(obs, rv, tv):
            if t[2, 0] <= 0:
                continue
            pred = cv.projectPoints(xyz, r, t, K, D)[0].reshape(-1, 2)
            quality[k, i] = float(np.mean(np.linalg.norm(pred - uv, axis=1)))
            T = np.eye(4)
            T[:3, :3] = cv.Rodrigues(r)[0]
            T[:3, 3] = t.ravel()
            poses[k][i] = T
    # Connect cameras through common stationary board views. Pick a medoid
    # across shared observations so one poor pose cannot dominate the rig.
    first = min(models)
    world = {first: np.eye(4)}
    edges = []
    while len(world) < len(models):
        choices = []
        for a in world:
            for b in models.keys() - world.keys():
                shared = sorted(poses[a].keys() & poses[b].keys())
                if not shared:
                    continue
                rel = [poses[b][i] @ np.linalg.inv(poses[a][i]) for i in shared]
                scores = [
                    np.median(
                        [
                            np.linalg.norm(t[:3, 3] - u[:3, 3])
                            + np.linalg.norm(t[:3, :3] - u[:3, :3])
                            for u in rel
                        ]
                    )
                    + 0.001 * (quality[a, i] + quality[b, i])
                    for i, t in zip(shared, rel)
                ]
                j = int(np.argmin(scores))
                choices.append(
                    (-len(shared), float(scores[j]), a, b, shared[j], rel[j])
                )
        check(choices, "机位之间没有共同标定板画面，无法连接全部位姿")
        neg, score, a, b, i, T = min(choices, key=lambda x: x[:4])
        world[b] = T @ world[a]
        edges.append(
            {
                "parent": a,
                "camera": b,
                "overlap": -neg,
                "view": i,
                "dispersion_score": score,
            }
        )
    for k, T in world.items():
        models[k]["world_to_camera"] = T.tolist()
    result = {
        "family": kind,
        "square_mm": mm,
        "origin": first,
        "units": "metres",
        "cameras": models,
        "edges": edges,
        "sources": [m["take"] for _, m in groups],
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    save_json(dest.with_name(dest.stem + "-" + uuid.uuid4().hex[:8] + ".json"), result)
    save_json(dest, result)
    return result


def quaternion(R):
    v = cv.Rodrigues(R)[0].ravel()
    theta = np.linalg.norm(v)
    return [math.cos(theta / 2), *(v * (math.sin(theta / 2) / theta if theta else 0.5))]


def nums(xs):
    return " ".join(format(float(x), ".16g") for x in xs)


def poses(folder, models, ids):
    sparse = folder / "sparse" / "0"
    sparse.mkdir(parents=True)
    cams = []
    imgs = []
    for i, k in enumerate(ids, 1):
        a = models[k]
        K = np.array(a["K"])
        T = np.array(a["world_to_camera"])
        cams.append(
            f"{i} PINHOLE " + nums([*a["size"], K[0, 0], K[1, 1], K[0, 2], K[1, 2]])
        )
        imgs.append(
            f"{i} " + nums([*quaternion(T[:3, :3]), *T[:3, 3]]) + f" {i} {k}.png\n"
        )
    (sparse / "cameras.txt").write_text("\n".join(cams) + "\n")
    (sparse / "images.txt").write_text("\n".join(imgs) + "\n")
    (sparse / "points3D.txt").write_text(
        "# Initial poses only. No triangulated points.\n"
    )


def dataset(folder, m, cal, step, first, count, abort):
    check(
        m["state"] == "complete" and not m["timing"]["flagged_rows"],
        "请先处理缺帧或对时异常",
    )
    ids = sorted(cid(k) for k in m["cameras"])
    video = m["mode"] == "V"
    n = m["timing"]["rows"]
    check(0 <= first < n, "起始帧越界")
    indices = list(range(first, min(n, first + count * step) if count else n, step))
    check(
        shutil.disk_usage(folder).free
        > len(indices) * len(ids) * m["width"] * m["height"] * 4 + 512 * 1024**2,
        "导出空间不足",
    )
    models = {}
    if cal:
        check(cal["family"] == family(m), "标定视野不匹配")
        models = {k: dict(a) for k, a in cal["cameras"].items()}
        for k in ids:
            check(
                k in models and models[k]["size"] == [m["width"], m["height"]],
                "标定缺少机位或尺寸不匹配",
            )
    tag = uuid.uuid4().hex[:10]
    dest = folder / (".building-" + tag)
    dest.mkdir()
    times = {i: {} for i in indices}
    frames = []
    for k in ids:
        check(not abort.is_set(), "已取消，已生成文件保留在 " + str(dest))
        src = source(folder, m, k)
        with (folder / "timing" / (k + ".csv")).open() as f:
            for row in csv.DictReader(f):
                i = int(row["seq"])
                if i in times:
                    times[i][k] = {
                        "utc_us": int(row["utc_us"]),
                        "tc": row["nominal_tc"],
                        "device_pts_us": int(row["device_pts_us"]),
                    }
        if video:
            run(
                [
                    tool("ffmpeg"),
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(src),
                    "-vf",
                    f"select=gte(n\\,{first})*not(mod(n-{first}\\,{step}))",
                    "-fps_mode",
                    "passthrough",
                    "-frames:v",
                    str(len(indices)),
                    "-threads",
                    "2",
                    "-compression_level",
                    "2",
                    str(dest / (k + "_%07d.png")),
                ]
            )
        if models:
            a = models[k]
            K = np.array(a["K"])
            D = np.array(a["D"])
            size = tuple(a["size"])
            adjusted, _ = cv.getOptimalNewCameraMatrix(K, D, size, 0, size)
            maps = cv.initUndistortRectifyMap(K, D, None, adjusted, size, cv.CV_16SC2)
            a.update(K=adjusted.tolist(), D=[0.0, 0.0, 0.0, 0.0])
        for j, i in enumerate(indices, 1):
            dst = dest / f"frame_{i:07d}" / "images" / (k + ".png")
            dst.parent.mkdir(parents=True, exist_ok=True)
            if video:
                (dest / (k + f"_{j:07d}.png")).replace(dst)
            else:
                write(dst, image(src))
            if models:
                write(dst, cv.remap(image(dst), *maps, cv.INTER_LINEAR))
                a = models[k]
                K = np.asarray(a["K"])
                T = np.linalg.inv(a["world_to_camera"]) @ np.diag([1, -1, -1, 1])
                frames.append(
                    dict(
                        file_path=dst.relative_to(dest).as_posix(),
                        transform_matrix=T.tolist(),
                        fl_x=K[0, 0],
                        fl_y=K[1, 1],
                        cx=K[0, 2],
                        cy=K[1, 2],
                        w=a["size"][0],
                        h=a["size"][1],
                        camera_model="OPENCV",
                        **dict(zip(["k1", "k2", "p1", "p2"], a["D"])),
                        time=(i - first) / max(1, indices[-1] - first),
                        utc_us=times[i][k]["utc_us"],
                    )
                )
    for i in indices:
        check(set(times[i]) == set(ids), "时间表不完整")
        sub = dest / f"frame_{i:07d}"
        save_json(sub / "timing.json", times[i])
        if models:
            poses(sub, models, ids)
    if models:
        save_json(dest / "transforms.json", {"frames": frames})
        save_json(dest / "calibration.json", cal)
    save_json(
        dest / "dataset.json",
        {
            "take": m["take"],
            "profile": m["profile"],
            "frames": indices,
            "calibrated": bool(models),
            "exposure": m.get("exposure_readback"),
            "imaging": m.get("imaging"),
            "note": "COLMAP initial poses only. Calibrated outputs are undistorted. Triangulate points if required by your trainer.",
        },
    )
    final = folder / ("GS_" + tag)
    dest.rename(final)
    return final
