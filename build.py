"""Reproducible ARM builds against the local CV610 SDK. Never accesses hardware."""

import hashlib
import os
import re
import struct
import subprocess
import tempfile
from pathlib import Path

W = Path(__file__).resolve().parent
D = Path(os.environ["AC_DEPS"]).resolve()
B = W / "bin"
C = W / "camera"
SDK = D / "SDK"
O = SDK / "out"
S = SDK / "mpp/sample/common"
A = SDK / "mpp/cbb/isp/user"
COM = A / "sensor/hi3516cv610/common"
DR = Path(os.environ["AC_SENSOR"]).resolve()
Z = Path(os.environ["AC_ZIG"]).resolve()
L = D / "sysroot/lib/a7_softfp_neon-vfpv4"
B.mkdir(exist_ok=True)
env = dict(
    os.environ,
    ZIG_GLOBAL_CACHE_DIR=str(Path(tempfile.gettempdir()) / "cv610-zig-cache"),
    ZIG_LOCAL_CACHE_DIR=str(Path(tempfile.gettempdir()) / "cv610-zig-local"),
)


def make(name, files, defs=()):
    auth = B / "auth.o"
    subprocess.run(
        [
            Z,
            "build-obj",
            C / "auth.zig",
            "-target",
            "arm-linux-musleabi",
            "-mcpu=cortex_a7",
            "-O",
            "ReleaseSmall",
            "-fno-stack-check",
            "-femit-bin=" + str(auth),
        ],
        check=True,
        env=env,
    )
    objs = [auth]
    for p in files:
        obj = B / (name + "_" + p.stem + ".o")
        objs.append(obj)
        args = [
            Z,
            "cc",
            "-target",
            "arm-linux-musleabi",
            "-mcpu=cortex_a7",
            "-std=gnu11",
            "-Os",
            "-ffunction-sections",
            "-fdata-sections",
            "-fno-common",
            "-Wno-unused-command-line-argument",
            "-Wno-macro-redefined",
            "-D_GNU_SOURCE",
            "-DSC450AI_MIPI_4M_30FPS_10BIT_SELECT",
            "-DSENSOR0_TYPE=SC450AI_MIPI_4M_30FPS_10BIT",
            "-DSENSOR1_TYPE=SC450AI_MIPI_4M_30FPS_10BIT",
            "-Dg_sns_sc450ai_obj=g_sns_sc835hai_obj",
            "-isystem",
            D / "sysroot/include",
        ]
        for i in [
            C,
            O / "include",
            S,
            COM,
            DR,
            A.parent / "include",
            A / "3a/include",
            A / "3a/sample",
            SDK / "mpp/sample",
        ]:
            args += ["-I", i]
        args += ["-D" + x for x in defs]
        subprocess.run(args + ["-c", p, "-o", obj], check=True, env=env)
    libs = [
        "ss_mpi",
        "ss_mpi_sysmem",
        "ss_mpi_sysbind",
        "ss_mpi_syskol",
        "ss_mpi_isp",
        "ot_mpi_isp",
        "ss_mpi_ae",
        "ss_mpi_awb",
        "dehaze",
        "drc",
        "ldci",
        "ir_auto",
        "extend_stats",
        "calcflicker",
        "bnr",
        "acs",
        "securec",
        "c",
        "m",
        "gcc",
        "gcc_eh",
    ]
    subprocess.run(
        [
            Z,
            "ld.lld",
            "-m",
            "armelf_linux_eabi",
            "-static",
            "--gc-sections",
            "-s",
            "-o",
            B / name,
            L / "crt1.o",
            L / "crti.o",
            D / "crtbeginT.o",
            *objs,
            "-L" + str(O / "lib"),
            "-L" + str(L),
            "-L" + str(D),
            "--start-group",
            *["-l" + x for x in libs],
            "--end-group",
            D / "crtend.o",
            L / "crtn.o",
        ],
        check=True,
        env=env,
    )
    b = (B / name).read_bytes()
    assert b[:6] == b"\x7fELF\x01\x01" and struct.unpack_from("<HH", b, 16) == (2, 40)
    print(name, len(b), hashlib.sha256(b).hexdigest())


if __name__ == "__main__":
    # Derive board-specific register values from the user's own sensor package.
    cfg = (
        (DR / "sc835hai_cfg.h")
        .read_bytes()
        .decode("latin1")
        .split("sc835hai_wdr_2t1_8m30_10bit[]", 1)[1]
        .split("};", 1)[0]
    )
    pairs = [
        (int(k, 16), int(v, 16))
        for k, v in re.findall(
            r"\{\s*(0x[\da-f]+)\s*,\s*(0x[\da-f]+)\s*\}", cfg, re.IGNORECASE
        )
    ]
    values = dict(pairs)
    values[0x4837] = 0x10
    keys = [
        0x36EA,
        0x36EB,
        0x36EC,
        0x36ED,
        0x37FA,
        0x37FB,
        0x37FC,
        0x37FD,
        0x4837,
        0x4851,
        0x4853,
        0x36E9,
        0x37F9,
    ]
    registers = [(0x36E9, 128), (0x37F9, 128)] + [(k, values[k]) for k in keys]
    (C / "clock_generated.inc").write_text(
        "static const unsigned pair[][2]={"
        + ",".join("{%d,%d}" % item for item in registers)
        + "};",
        encoding="ascii",
    )
    raw = (DR / "sc835hai_sensor_ctrl.c").read_bytes().decode("latin1")
    if raw.count("sc835hai_default_reg_init(cis);") != 1:
        raise ValueError("Unsupported driver revision")
    (C / "control_generated.inc").write_bytes(
        raw.replace(
            "sc835hai_default_reg_init(cis);",
            "sc835hai_default_reg_init(cis); if(timing(cis))return TD_FAILURE;",
        ).encode("latin1")
    )
    raw = (DR / "sc835hai_cmos.c").read_bytes().decode("latin1")
    a, b = raw.split("static cis_info *cmos_get_info", 1)
    (C / "sensor_generated.inc").write_bytes(
        (
            a
            + "static cis_info *cmos_get_info"
            + b.replace("SC835HAI_VMAX_LINEAR", "(selected->vts)")
        ).encode("latin1")
    )
    make(
        "agent",
        [
            C / "pipeline.c",
            C / "sensor.c",
            C / "control.c",
            COM / "sensor_common.c",
            *[S / ("sample_comm_" + n + ".c") for n in ("sys", "vi", "isp", "vpss")],
            C / "arraycam.c",
        ],
        ["AGENT"],
    )
