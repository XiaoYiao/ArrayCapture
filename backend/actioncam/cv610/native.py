"""ArrayCapture 0.5 control and length-prefixed JPEG transport."""

import re
import socket
import struct
from contextlib import contextmanager

PORT = 9862


@contextmanager
def connect(bind, ip, cam, op):
    if not re.fullmatch(r"cam_[0-9a-f]{6}", cam):
        raise ValueError("机位编号无效")
    with socket.create_connection(
        (ip, PORT), timeout=3, source_address=(bind, 0)
    ) as sock:
        verb, space, args = op.partition(" ")
        sock.sendall(f"{verb} {cam}{space}{args}\n".encode("ascii"))
        with sock.makefile("rb") as f:
            yield f


def exposure(bind, ip, cam, pair=None):
    op = "GET" if pair is None else "SET %d %d" % pair
    with connect(bind, ip, cam, op) as f:
        fields = f.readline(200).decode("ascii").split()
    if len(fields) == 4 and fields[:2] == ["SLEEP", cam]:
        u, i = map(int, fields[2:])
        if pair is not None and (u, i) != pair:
            raise ValueError("待机设置未确认")
        return dict(
            us=u, iso=i, sleeping=True, actual_us=None, actual_iso=None, limit_us=39840
        )
    if len(fields) != 10 or fields[:2] != ["AE", cam]:
        raise ValueError("曝光未确认，检查机位身份、温度及相机连接")
    u, i, actual, iso, limit, a, d, g = map(int, fields[2:])
    if pair is not None and (u, i) != pair:
        raise ValueError("机位回读与下发值不一致")
    return dict(
        us=u,
        iso=i,
        actual_us=actual,
        actual_iso=iso,
        limit_us=limit,
        analog=a / 1024,
        digital=d / 1024,
        isp_gain=g / 1024,
    )


def frame(f):
    header = f.read(4)
    if len(header) != 4:
        raise ValueError("等待相机画面")
    size = struct.unpack(">I", header)[0]
    if not 4 <= size <= 12582912:
        raise ValueError("画面长度异常")
    data = f.read(size)
    if (
        len(data) != size
        or not data.startswith(b"\xff\xd8")
        or not data.endswith(b"\xff\xd9")
    ):
        raise ValueError("画面不完整")
    return data


def preview(bind, ip, cam, full=False):
    with connect(bind, ip, cam, "FULL" if full else "FRAME") as f:
        return frame(f)


def identify_burst(bind, ip, cam):
    with connect(bind, ip, cam, "FIND") as f:
        data = f.read(65536)
    if len(data) != 65536:
        raise ValueError("查找数据未收齐")
    return data
