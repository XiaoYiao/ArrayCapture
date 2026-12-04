import React, { useState } from "react";
import "./studio.css";
type Look = Record<string, number>;
type Health = {
  version: string;
  uptime: number;
  available_kib: number;
  queued: number;
  retries: number;
  clock_age: number;
  at: number;
  rtt: number;
  frames: number;
};
type Sync = {
  frame: number;
  rows: number;
  median: number;
  p95: number;
  maximum: number;
  margin: number;
  held: number;
  gaps: number;
  drift: number;
  pc_pending: number;
  pc_limit: number;
  retries: number;
};
export type StudioState = {
  free: number;
  health: Record<string, Health>;
  reboots: Record<string, unknown>;
  presets: string[];
  sync: Sync | null;
  job: {
    running?: boolean;
    ready?: boolean;
    status?: string;
    colors?: Record<string, { values: Look; awake: boolean; wb: number[] }>;
  };
};
type Props = {
  data: StudioState;
  ids: string[];
  peers: {
    id: string;
    ip: string;
    temperature?: { c: number | null } | null;
    exposure?: { sleeping?: boolean } | null;
  }[];
  groups: { key: string; take: string; state: string; profile?: string }[];
  rate: number;
  profile: string;
  phase: string;
  disabled: boolean;
  run: (path: string, body?: unknown, save?: boolean) => unknown;
};
const defaults: Look = {
  red: 0,
  green: 0,
  blue: 0,
  saturation: -1,
  contrast: -1,
  sharp: 100,
  nr: -1,
  gamma: 100,
};
const fields: [string, string, number, number][] = [
  ["red", "红增益", 0, 4095],
  ["green", "绿增益", 0, 4095],
  ["blue", "蓝增益", 0, 4095],
  ["saturation", "饱和度", -1, 100],
  ["contrast", "对比度", -1, 100],
  ["sharp", "锐度 %", 0, 200],
  ["gamma", "Gamma %", 60, 160],
];
const tabs = ["画质与预设", "连拍与定时", "标定与导出", "诊断与升级"];
const ms = (v: number) => (v / 1000).toFixed(2) + " ms";
export function SyncPanel({ value: v }: { value: Sync | null }) {
  if (!v) return null;
  return (
    <section
      className={
        "panel pro-sync " +
        (v.margin >= 50000 || v.gaps || v.held ? "attention" : "")
      }
    >
      <b>同帧采集时间 · 最近 {v.rows} 帧</b>
      <div className="pro-stats">
        {[
          ["中位", ms(v.median)],
          ["P95", ms(v.p95)],
          ["最大", ms(v.maximum)],
          ["含网络余量", ms(v.margin)],
          ["首尾变化", ms(v.drift)],
          ["间隔异常", v.gaps],
          ["延用对时", v.held],
          ["已重连", v.retries],
          [
            "电脑待写 / 缓冲",
            ((v.pc_pending || 0) / 1048576).toFixed(1) +
              " / " +
              ((v.pc_limit || 0) / 1048576).toFixed(0) +
              " MiB",
          ],
        ].map(([k, x]) => (
          <span key={k}>
            {k}
            <strong>{x}</strong>
          </span>
        ))}
      </div>
      <small>
        共同帧序号 {v.frame} ·
        仅统计已收到的时间戳，暂存模式在回传时更新。最终结果以归档为准。实时拉流积压时预览会降帧，检测到任一机位队列达到
        70% 时请求整组停录。
      </small>
    </section>
  );
}
export default function Studio({
  data: d,
  ids,
  peers,
  groups,
  rate,
  profile,
  phase,
  disabled,
  run,
}: Props) {
  const [tab, T] = useState(0),
    [v, V] = useState<Look>(defaults),
    [ref, R] = useState(""),
    [name, N] = useState(""),
    [chosen, G] = useState<string[]>([]),
    [path, P] = useState(""),
    [hash, H] = useState(""),
    [cal, C] = useState(true),
    [mode, M] = useState("R"),
    [date, D] = useState(""),
    [a, A] = useState<Look>({
      total: 4,
      pre: 1,
      us: 8000,
      iso: 400,
      step: 1,
      count: 3,
      repeat: 5,
      interval: 10,
      mm: 30,
      stride: 1,
      frame: 0,
      limit: 1,
      angle: 180,
    });
  const locked = disabled || phase !== "idle",
    no = locked || !ids.length,
    reference = ids.includes(ref) ? ref : ids[0] || "",
    job = d.job;
  const send = (op: string, extra: object = {}, save = false) =>
    run("studio", { op, ids, ...extra }, save);
  const num = (
    key: string,
    label: string,
    min: number,
    max: number,
    step = 1,
  ) => (
    <label key={key}>
      {label}
      <input
        type="number"
        min={min}
        max={max}
        step={step}
        value={a[key]}
        onChange={(e) => A({ ...a, [key]: +e.target.value })}
      />
    </label>
  );
  const btn = (label: string, fn: () => void, off = no, primary = false) => (
    <button
      className={"btn " + (primary ? "primary" : "")}
      disabled={off}
      onClick={fn}
    >
      {label}
    </button>
  );
  const fps = profile.endsWith("60")
    ? 60
    : profile.includes("26")
      ? 26
      : profile.endsWith("20")
        ? 20
        : 25;
  const shutter = (us: number) => run("exposure", { ids, us, iso: a.iso });
  const bps = ids.length * rate;
  return (
    <div className="pro">
      <section className="panel">
        <div className="pro-stats">
          <span>
            已选机位<strong>{ids.length}</strong>
          </span>
          <span>
            目标总码率<strong>{bps} Mbps</strong>
          </span>
          <span>
            可用空间<strong>{(d.free / 1e9).toFixed(1)} GB</strong>
          </span>
          <span>
            预留双份归档后约
            <strong>
              {bps
                ? Math.floor((d.free * 4) / (bps * 1e6 * 60)) + " 分钟"
                : "—"}
            </strong>
          </span>
        </div>
        <div className="pro-tabs">
          {tabs.map((t, i) => (
            <button
              key={t}
              className={"btn " + (i === tab ? "primary" : "")}
              aria-pressed={i === tab}
              onClick={() => T(i)}
            >
              {t}
            </button>
          ))}
        </div>
        {job.status && (
          <div role="status" className="pro-status">
            {job.status}
          </div>
        )}
        {job.running && (
          <div className="cv-bar">
            {job.ready && btn("同步触发连拍", () => send("fire"), false, true)}
            {btn("取消后续任务", () => send("cancel"), false)}
          </div>
        )}
      </section>
      {[
        <>
          <h2>整组画质 · 也可只勾选一台微调</h2>
          <p>
            先打开参考机预览，让白平衡稳定。锁定会把参考机当前 RGB
            增益同步给选中机位。三个增益均为 0 时使用自动白平衡，手动范围为
            64–4095。
          </p>
          <div className="cv-bar">
            <label>
              参考机
              <select value={reference} onChange={(e) => R(e.target.value)}>
                {ids.map((k) => (
                  <option key={k}>{k}</option>
                ))}
              </select>
            </label>
            {btn("读取机位设置", () => send("read"))}
            {btn("统一并锁定白平衡", () => send("lock", { reference }))}
          </div>
          {ids.map((k) => {
            const r = job.colors?.[k];
            return r ? (
              <div className="cv-bar" key={k}>
                <span>
                  {k} · {r.awake ? "实测 " + r.wb.join(" / ") : "待机"} ·
                  保存增益{" "}
                  {["red", "green", "blue"].map((x) => r.values[x]).join(" / ")}
                </span>
                {btn("载入参数", () => V(r.values), locked)}
              </div>
            ) : null;
          })}
          <div className="pro-fields">
            {fields.map(([key, label, min, max]) => (
              <label key={key}>
                {label}
                <input
                  type="number"
                  min={min}
                  max={max}
                  value={v[key]}
                  onChange={(e) => V({ ...v, [key]: +e.target.value })}
                />
              </label>
            ))}
            <label>
              传感器降噪
              <select
                value={v.nr}
                onChange={(e) => V({ ...v, nr: +e.target.value })}
              >
                <option value={-1}>原厂设置</option>
                <option value={0}>关闭</option>
                <option value={1}>开启</option>
              </select>
            </label>
          </div>
          <p>
            饱和度和对比度填 −1 沿用原厂设置，锐度和 Gamma 的基准为 100%。RAW
            保留原始像素。载入参数只修改待发送值。
          </p>
          <div className="cv-bar">
            {btn("发送画质", () => send("set", { values: v }), no, true)}
            {btn("填入原厂默认值", () => V(defaults), locked)}
          </div>
          <h3>快门与照明</h3>
          <div className="pro-fields">
            {num("angle", "快门角度 °", 1, 360)}
            {num("iso", "固定 ISO", 100, 6400)}
          </div>
          <div className="cv-bar">
            {btn("按 " + fps + " fps 发送快门角度", () =>
              shutter(
                Math.min(
                  39840,
                  Math.floor(1e6 / fps) - 160,
                  Math.max(100, Math.round((a.angle * 1e6) / (360 * fps))),
                ),
              ),
            )}
            {btn("50 Hz · 1/100 秒", () => shutter(10000))}
            {btn("60 Hz · 1/120 秒", () => shutter(8333))}
          </div>
          <h3>逐机保存画质和曝光</h3>
          <div className="cv-bar">
            <input
              aria-label="预设名称"
              placeholder="新预设名称"
              value={name}
              onChange={(e) => N(e.target.value)}
            />
            {btn("保存预设", () => send("save", { name }), no || !name.trim())}
            <select
              aria-label="已有预设"
              value={d.presets.includes(name) ? name : ""}
              onChange={(e) => N(e.target.value)}
            >
              <option value="">选择预设</option>
              {d.presets.map((k) => (
                <option key={k}>{k}</option>
              ))}
            </select>
            {btn(
              "恢复到选中机位",
              () => send("restore", { name }),
              no || !d.presets.includes(name),
            )}
          </div>
        </>,
        <>
          <h2>4K RAW 连拍与预拍</h2>
          <p>
            预备后相机持续覆盖 DDR
            中的旧画面。点击触发后保留指定张数的历史照片，其余在触发后采集。90
            秒未触发自动取消。每组分别生成 DNG 和时间表。
          </p>
          <div className="pro-fields">
            {num("total", "每机总张数", 2, 8)}
            {num("pre", "其中预拍张数", 0, a.total - 1)}
          </div>
          {btn(
            "预备 RAW 连拍",
            () => send("burst", { total: a.total, pre: a.pre }, true),
            no || a.pre >= a.total,
            true,
          )}
          <h3>静物 HDR</h3>
          <p>
            各档重新预备，临时改变快门并核对实际曝光。请固定相机、光照和主体。输出线性
            HDR、预览 PNG 和各档原片。
          </p>
          <div className="pro-fields">
            {num("us", "中心快门 µs", 100, 39840)}
            {num("iso", "ISO", 100, 6400)}
            {num("count", "曝光档数", 3, 5, 2)}
            {num("step", "档距 EV", 0.25, 2, 0.25)}
          </div>
          {btn("拍摄并合成 HDR", () =>
            send(
              "hdr",
              { us: a.us, iso: a.iso, count: a.count, step: a.step },
              true,
            ),
          )}
          <h3>定时与延时摄影</h3>
          <p>
            使用电脑本地时间，留空约 5
            秒后起拍。每组提前预备，错过计划时刻会停止并提示。请保持控制台运行。
          </p>
          <div className="pro-fields">
            <label>
              首次拍摄
              <input
                type="datetime-local"
                step="1"
                value={date}
                onChange={(e) => D(e.target.value)}
              />
            </label>
            <label>
              格式
              <select value={mode} onChange={(e) => M(e.target.value)}>
                <option value="R">RAW + DNG</option>
                <option value="P">JPEG</option>
                <option value="L">YUV + PNG</option>
              </select>
            </label>
            {num("repeat", "组数", 1, 10000)}
            {num("interval", "间隔秒，建议 ≥ 10", 5, 86400)}
          </div>
          {btn("启动定时拍摄", () =>
            send(
              "schedule",
              {
                mode,
                count: a.repeat,
                interval: a.interval,
                first: date ? Date.parse(date) / 1000 : 0,
              },
              true,
            ),
          )}
        </>,
        <>
          <h2>镜头与阵列标定</h2>
          <p>
            <a href="/api/v2/cv610/board.png" download>
              下载 7 × 10 ChArUco 标定板
            </a>
            。平整打印，实测一个方格边长。固定相机和焦点，每组移动标定板并保持静止，覆盖中心与边缘。每机至少
            6 组，建议 12
            组以上。相邻机位需看到同一块板。录像使用首帧，裁切模式单独标定。
          </p>
          <div className="pro-list">
            {groups
              .filter((g) => g.state === "complete")
              .map((g) => (
                <label key={g.key}>
                  <input
                    type="checkbox"
                    checked={chosen.includes(g.key)}
                    onChange={(e) =>
                      G(
                        e.target.checked
                          ? [...chosen, g.key]
                          : chosen.filter((x) => x !== g.key),
                      )
                    }
                  />
                  {g.take} · {g.profile}
                </label>
              ))}
            {!groups.some((g) => g.state === "complete") && "暂无完整拍摄组"}
          </div>
          <div className="cv-bar">
            {btn("清空选择", () => G([]), !chosen.length)}
            {num("mm", "实测方格边长 mm", 1, 500, 0.01)}
            {btn(
              "标定 " + chosen.length + " 组",
              () => send("calibrate", { groups: chosen, mm: a.mm }),
              disabled || chosen.length < 6,
              true,
            )}
          </div>
          <h3>3DGS / 4DGS 数据集</h3>
          <p>
            上方仅选一组。按机位和帧整理
            PNG、时间戳及曝光。启用标定后使用最近一次同视野标定，输出 COLMAP
            初始位姿、去畸变图像和
            transforms.json。更换镜头或移动机位后请重新标定。点云仍需三角化。
          </p>
          <div className="pro-fields">
            {num("frame", "起始帧", 0, 10000000)}
            {num("stride", "每隔多少帧取一帧", 1, 100000)}
            {num("limit", "最多组数，0 为全部", 0, 100000)}
          </div>
          <label>
            <input
              type="checkbox"
              checked={cal}
              onChange={(e) => C(e.target.checked)}
            />
            使用已标定的内外参
          </label>
          <div className="cv-bar">
            {btn(
              "导出到拍摄组目录",
              () =>
                send("dataset", {
                  groups: chosen,
                  calibrated: cal,
                  frame: a.frame,
                  stride: a.stride,
                  limit: a.limit,
                }),
              disabled || chosen.length !== 1,
              true,
            )}
          </div>
        </>,
        <>
          <h2>开拍检查与重启记录</h2>
          <p>
            选中机位预计写入 {(bps / 8).toFixed(1)} MB/s。建议持续写速至少{" "}
            {((bps / 8) * 1.3).toFixed(1)}{" "}
            MB/s。测速会在当前保存目录写入临时文件，完成后自动移除。
          </p>
          {btn("测试保存盘写速", () => send("disk", {}, true), locked)}
          <p>
            短时卡顿先用电脑内存缓冲。实时录像中，每机电脑队列达到 70%
            或剩余空间接近封装所需容量时请求整组停录。长时间写速不足请改用更快的保存盘，或降低码率、减少机位。
          </p>
          <p>
            待机时不启动成像。系统可用内存不含媒体专用区域。诊断保存在控制台
            data/cv610/diagnostics 中。固件未响应时会保留最后一次采样。
          </p>
          {Array.from(
            new Set([...peers.map((p) => p.id), ...Object.keys(d.health)]),
          ).map((k) => {
            const h = d.health[k],
              p = peers.find((x) => x.id === k);
            return (
              <article className="pro-device" key={k}>
                <b>
                  {p?.ip || k} ·{" "}
                  {p ? (p.exposure?.sleeping ? "待机" : "在线") : "离线"}{" "}
                  {p?.temperature?.c} {p ? "°C" : ""}
                </b>
                {!!d.reboots[k] && <strong> 检测到重启</strong>}
                <p>
                  {h
                    ? [
                        h.version,
                        Date.now() / 1000 - h.at > 6 ? "采样过期" : "刚刚更新",
                        "运行 " + h.uptime + " 秒",
                        "系统可用 " +
                          Math.round(h.available_kib / 1024) +
                          " MiB",
                        "队列 " + (h.queued / 1048576).toFixed(1) + " MiB",
                        "重连 " + h.retries + " 次",
                        h.clock_age < 0
                          ? "未在采集或等待对时"
                          : "对时样本 " +
                            Math.round(h.clock_age / 1000) +
                            " ms",
                      ].join(" · ")
                    : "等待 0.9 诊断"}
                </p>
              </article>
            );
          })}
          <h3>批量升级相机应用</h3>
          <p>
            仅使用可信的本板 ARM 应用。填写电脑上的绝对路径和独立核对的
            SHA-256。先关闭预览。控制台按机位配对、备份、安装和回读，失败即暂停。未确认的试运行版本会尝试回退。请保持电脑与相机供电。
          </p>
          <div className="pro-fields">
            <label>
              应用文件
              <input
                value={path}
                onChange={(e) => P(e.target.value)}
                placeholder="arraycam.bin"
              />
            </label>
            <label>
              SHA-256
              <input value={hash} onChange={(e) => H(e.target.value.trim())} />
            </label>
          </div>
          {btn(
            "逐台备份并升级",
            () => {
              if (
                confirm(
                  "将重启 " +
                    ids.length +
                    " 台相机的采集服务。已确认文件来源、板型与校验值？",
                )
              )
                send("upgrade", { path, digest: hash });
            },
            no || !path || !/^[a-f0-9]{64}$/i.test(hash),
          )}
        </>,
      ].map((body, i) => (
        <div
          key={i}
          className={"pro-pane " + (tab === i ? "shown" : "")}
          inert={tab !== i}
          aria-hidden={tab !== i}
        >
          <div>
            <section className="panel">{body}</section>
          </div>
        </div>
      ))}
    </div>
  );
}
