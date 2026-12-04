"""Lossless SC835HAI RAW10 to uncompressed little-endian DNG, no demosaic."""

import datetime as dt
import json
import struct
from .capture import check, digest

W, H = 3840, 2160


def unpack(data):
    """Four little-endian 10-bit samples occupy five bytes. Work in byte lanes."""
    check(len(data) % 5 == 0, "RAW10 数据不完整")
    out = bytearray(len(data) // 5 * 8)
    for i in range(4):
        shift = i * 2
        a, b = data[i::5], data[i + 1 :: 5]
        if shift:
            lo = a.translate(bytes(x >> shift for x in range(256)))
            hi = b.translate(bytes((x << (8 - shift)) & 255 for x in range(256)))
            a = (int.from_bytes(lo, "little") | int.from_bytes(hi, "little")).to_bytes(
                len(a), "little"
            )
        out[2 * i :: 8] = a
        out[2 * i + 1 :: 8] = b.translate(bytes((x >> shift) & 3 for x in range(256)))
    return out


def value(kind, *items):
    fmt = {1: "B", 3: "H", 4: "I", 5: "II", 10: "ii"}[kind]
    return kind, struct.pack("<" + fmt * (len(items) // len(fmt)), *items)


def ascii_tag(s):
    return 2, s.encode("ascii") + b"\0"


def ifd(tags, base):
    head = bytearray(struct.pack("<H", len(tags)))
    extra = bytearray()
    for tag, (kind, data) in sorted(tags.items()):
        count = len(data) // {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 10: 8}[kind]
        head.extend(struct.pack("<HHI", tag, kind, count))
        if len(data) <= 4:
            head.extend(data.ljust(4, b"\0"))
        else:
            head.extend(struct.pack("<I", base + 6 + 12 * len(tags) + len(extra)))
            extra.extend(data)
            if len(extra) % 2:
                extra.append(0)
    return bytes(head) + bytes(4) + bytes(extra)


def header(info):
    stamp = dt.datetime.fromtimestamp(info["utc_us"] // 1000000, dt.timezone.utc)
    date = ascii_tag(stamp.strftime("%Y:%m:%d %H:%M:%S"))
    matrix = info.get("matrix", [])
    light = info.get("illuminant", 0)
    check(len(matrix) == 9 and any(matrix) and light, "缺少 ISP 色彩矩阵，保留原始数据")
    r, g, b = info["wb"]
    check(min(r, g, b) > 0, "白平衡无效，保留原始数据")
    tags = {
        254: value(4, 0),
        256: value(4, W),
        257: value(4, H),
        258: value(3, 16),
        259: value(3, 1),
        262: value(3, 32803),
        271: ascii_tag("ArrayCapture"),
        272: ascii_tag("SC835HAI"),
        273: value(4, 0),
        274: value(3, 1),
        277: value(3, 1),
        278: value(4, H),
        279: value(4, W * H * 2),
        284: value(3, 1),
        305: ascii_tag("ArrayCapture 0.6"),
        306: date,
        34665: value(4, 0),
        33421: value(3, 2, 2),
        33422: value(1, 2, 1, 1, 0),
        50706: value(1, 1, 4, 0, 0),
        50707: value(1, 1, 1, 0, 0),
        50708: ascii_tag("ArrayCapture SC835HAI"),
        50710: value(1, 0, 1, 2),
        50711: value(3, 1),
        50714: value(3, 65),
        50717: value(4, 1023),
        50721: value(10, *[y for x in matrix for y in (x, 10000)]),
        50728: value(5, g, r, 1, 1, g, b),
        50778: value(3, light),
    }
    exif = {
        36867: date,
        36881: ascii_tag("+00:00"),
        37521: ascii_tag(f"{info['utc_us'] % 1000000:06d}"),
    }
    if info.get("exposure_us"):
        exif[33434] = value(5, info["exposure_us"], 1000000)
    if 0 < info.get("iso", 0) <= 65535:
        exif[34855] = value(3, info["iso"])
    pos = 8 + len(ifd(tags, 8))
    ext = ifd(exif, pos)
    tags[34665] = value(4, pos)
    tags[273] = value(4, pos + len(ext))
    return b"II*\0\x08\0\0\0" + ifd(tags, 8) + ext


def package(folder, cam, n):
    src = folder / "spool" / (cam + ".raw")
    info = json.loads(src.with_suffix(".json").read_text(encoding="utf8"))
    stride = info["stride"]
    check(
        n == 1
        and info["format"] == "bggr10"
        and 4800 <= stride <= 7680
        and src.stat().st_size == stride * H,
        "RAW 长度或布局异常",
    )
    dest = folder / "images" / (cam + ".dng")
    dest.parent.mkdir(exist_ok=True)
    tmp = dest.with_suffix(".partial.dng")
    h = header(info)
    with src.open("rb") as f, tmp.open("wb") as out:
        out.write(h)
        for _ in range(0, H, 48):
            rows = f.read(stride * 48)
            out.write(
                unpack(
                    b"".join(rows[j : j + 4800] for j in range(0, len(rows), stride))
                )
            )
    check(tmp.stat().st_size == len(h) + W * H * 2, "DNG 长度异常")
    tmp.replace(dest)
    return dict(
        path=dest.relative_to(folder).as_posix(),
        bytes=dest.stat().st_size,
        sha256=digest(dest),
        source=src.relative_to(folder).as_posix(),
        source_sha256=digest(src),
        black_level=65,
        white_level=1023,
        **info,
    )
