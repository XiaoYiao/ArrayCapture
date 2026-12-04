import Studio, { SyncPanel, type StudioState } from "./Studio";
import { SlidersHorizontal } from "lucide-react";
import Exposure, { type Reading } from "./CV610Exposure";
import Monitor from "./CV610Monitor";
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Camera,
  ChevronRight,
  Layers,
  Radio,
  FolderOpen,
  Video,
  Square,
  Play,
  Eye,
  Check,
  ArrowLeft,
  Network,
  Image as Photo,
} from "lucide-react";
import { useProductionMotion } from "./productionMotion";
import "./cv610.css";

const formats = {
  "1440p60": "2560 × 1440 · 60 fps",
  "1080p60": "1920 × 1080 · 60 fps",
  "4k25": "3840 × 2160 · 25 fps",
  "4k20": "3840 × 2160 · 20 fps",
  "4k26avc": "4K · 26 fps · H.264 试验",
  "4k26hevc": "4K · 26 fps · H.265 试验",
};
type Profile = keyof typeof formats;
type Settings = {
  gop?: number;
  transfer: "stream" | "store";
  profile: Profile;
  bind: string;
  targets: string[];
  folder: string;
  project: string;
  port: number;
  upload_port: number;
  rate: number;
  beacon: boolean;
  keep: boolean;
  aliases: Record<string, string>;
};
type Device = {
  native?: boolean;
  raw?: boolean;
  max_rate?: number;
  capacity?: number;
  store?: boolean;
  used?: number;
  exposure?: Reading | null;
  exposure_error?: string;
  protected?: boolean;
  temperature?: {
    state: "normal" | "warning" | "cooling" | "fault";
    c: number | null;
    peak: number | null;
  } | null;
  id: string;
  ip: string;
  firmware?: string;
  mac?: string;
  busy?: boolean;
  active?: boolean;
  profiles?: Profile[];
  yuv?: boolean;
  checked?: number;
};
type Group = {
  profile?: Profile;
  key: string;
  title: string;
  take: string;
  path: string;
  state: string;
  protocol: string;
  mode: string;
  cameras: string[];
  files: string[];
  errors: Record<string, string>;
  delays?: number[];
  spread?: number;
  counts?: Record<string, number>;
  flagged?: number;
  expected?: number;
  buffer_bytes?: Record<string, number>;
  buffer_peak_bytes?: Record<string, number>;
  transfer?: string;
  capacity_stop?: string;
  holdover?: Record<string, number>;
  timecode?: string;
  aliases?: Record<string, string>;
};
type State = {
  studio?: StudioState;
  locating?: {
    id: string;
    ip: string;
    pulse: boolean;
    on: boolean;
    frames: number;
    bytes: number;
  };
  settings: Settings;
  devices: Device[];
  peers: Device[];
  phase: string;
  task: string;
  message: string;
  received: number;
  groups: Group[];
  failures: Record<string, string>;
  isp: Record<string, { config?: string; live?: string; error?: string }>;
  legacy_targets: string[];
  legacy_error: string;
  active_transfer?: string;
  armed_mode?: string;
};
const api = "/api/v2/cv610/";
const phases: Record<string, string> = {
  off: "接收未启动",
  idle: "等待相机",
  arming: "正在预备",
  ready: "已就绪",
  shooting: "正在收图",
  recording: "录像中",
  draining: "正在收尾",
  packing: "正在封装",
  complete: "已归档",
  review: "需检查",
  receiving: "接收中",
  checking: "校验中",
  preparing: "准备中",
};
const pages = [
  ["devices", "设备与预览", Network],
  ["capture", "同步采集", Camera],
  ["groups", "拍摄组", Layers],
  ["studio", "专业工具", SlidersHorizontal],
] as const;

async function request(path: string, body?: unknown): Promise<State> {
  const r = await fetch(
    api + path,
    body === undefined
      ? { cache: "no-store" }
      : {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Action-Console": "1",
          },
          body: JSON.stringify(body),
        },
  );
  const v = await r.json();
  if (!r.ok)
    throw Error(
      typeof v.detail === "string" ? v.detail : JSON.stringify(v.detail),
    );
  return v;
}
function Groups({
  groups,
  run,
  disabled,
}: {
  groups: Group[];
  run: (p: string, b?: unknown) => void;
  disabled: boolean;
}) {
  const [step, S] = useState(20);
  const [query, Q] = useState(""),
    [review, F] = useState(false);
  const found = groups.filter(
    (g) =>
      (!review || g.state === "review") &&
      [g.title, g.take, g.path, ...g.cameras, ...Object.values(g.aliases || {})]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  return (
    <>
      {!groups.length && (
        <section className="panel cv-empty">
          <Layers />
          <h2>尚无阵列拍摄组</h2>
          <p>
            完成一次拍照或录像后，可在这里查看逐机素材、时间检查和保存位置。
          </p>
        </section>
      )}
      {!!groups.length && (
        <div className="cv-bar ac-filter">
          <input
            type="search"
            aria-label="查找拍摄组"
            placeholder="搜索项目、拍摄编号或机位"
            value={query}
            onChange={(e) => Q(e.target.value)}
          />
          <label>
            <input
              type="checkbox"
              checked={review}
              onChange={(e) => F(e.target.checked)}
            />{" "}
            只看待复核
          </label>
          <span>
            {found.length} / {groups.length} 组
          </span>
        </div>
      )}
      {!!groups.length && !found.length && (
        <p>没有匹配的拍摄组。请调整搜索词或取消筛选。</p>
      )}
      {found.map((g) => {
        const path = "groups/" + g.key + "/";
        return (
          <section className="panel" key={g.key}>
            <div className="cv-bar">
              <h2>{g.title}</h2>
              <span className={"cv-tag " + g.state}>
                {phases[g.state] || g.state}
              </span>
            </div>
            <p>
              {g.mode === "V" && g.profile && formats[g.profile] + "　·　"}
              {g.take}　·　
              {g.mode === "V"
                ? "录像"
                : g.mode === "R"
                  ? "传感器 RAW · DNG"
                  : g.mode === "L"
                    ? "YUV 原帧 + PNG"
                    : "JPEG 照片"}
              　·　
              {g.files.length}/{g.cameras.length} 台　·　
              {g.protocol === "snap" ? "SNAP" : "ArrayCapture"}
            </p>
            {g.transfer && (
              <p>
                {g.transfer === "store" ? "内存暂存" : "实时拉流"}
                {g.capacity_stop &&
                  " · " + g.capacity_stop + " 达到暂存阈值，整组已停录"}
              </p>
            )}
            <p className="cv-path">{g.path}</p>
            {Object.entries(g.buffer_bytes || {}).map(([id, cap]) => (
              <small key={id}>
                {g.aliases?.[id] || id} · DDR 峰值{" "}
                {g.buffer_peak_bytes?.[id] === undefined
                  ? "未收到"
                  : (g.buffer_peak_bytes[id] / 1048576).toFixed(1) +
                    " MiB"}{" "}
                / {cap / 1048576} MiB · 沿用上次对时{" "}
                {g.holdover?.[id] ?? "待核对"} 帧<br />
              </small>
            ))}
            {g.mode === "V" && g.expected != null && (
              <p>
                每机预期 {g.expected} 帧 · 时间检查异常 {g.flagged} 组 · 实收{" "}
                {Object.entries(g.counts || {})
                  .map(([id, n]) => (g.aliases?.[id] || id) + " " + n + " 帧")
                  .join(" / ")}
              </p>
            )}
            {g.delays && (
              <p>
                主机下发到首帧时间戳{" "}
                {g.delays.map((v) => (v / 1000).toFixed(2)).join(" 至 ")}{" "}
                ms。实际曝光同步需用光学计时板验证。
              </p>
            )}
            <div className="cv-bar">
              <span>
                {g.timecode ? "UTC " + g.timecode + "　" : ""}
                {g.cameras.length === 1
                  ? "单机拍摄，未测机间同步"
                  : g.spread != null
                    ? "最大时间戳差 " + (g.spread / 1000).toFixed(3) + " ms"
                    : "无可比较的跨机时间戳"}
              </span>
              <button className="btn" onClick={() => run(path + "open")}>
                <FolderOpen size={15} />
                打开目录
              </button>
              <a
                className="btn"
                href={api + path + "file/manifest"}
                target="_blank"
                rel="noreferrer"
              >
                清单
              </a>
              {g.protocol === "array" && g.state === "complete" && (
                <a
                  className="btn"
                  href={api + path + "file/alignment"}
                  download="alignment.csv"
                >
                  逐帧对齐表
                </a>
              )}
            </div>
            {Object.entries(g.errors).map(([k, v]) => (
              <p className="cv-err" key={k}>
                {k} · {v}
              </p>
            ))}
            {g.mode === "V" && g.state === "complete" && (
              <div className="cv-bar">
                <label>
                  每隔
                  <input
                    className="cv-num"
                    type="number"
                    min={1}
                    value={step}
                    onChange={(e) => S(+e.target.value)}
                  />
                  帧导出一组
                </label>
                <button
                  className="btn"
                  disabled={disabled || step < 1}
                  onClick={() => run(path + "export", { step })}
                >
                  导出多视角 PNG
                </button>
              </div>
            )}
            <details>
              <summary>逐机素材 · {g.files.length}</summary>
              <div className="cv-gallery">
                {g.cameras.map((id) =>
                  g.files.includes(id) ? (
                    <a
                      key={id}
                      href={api + path + "file/" + id}
                      target="_blank"
                      rel="noreferrer"
                    >
                      {g.mode === "R" ? (
                        <span>下载 DNG · </span>
                      ) : g.mode !== "V" ? (
                        <img
                          loading="lazy"
                          src={api + path + "file/" + id}
                          alt={id}
                        />
                      ) : (
                        <Video size={16} />
                      )}
                      {g.aliases?.[id] || id}
                    </a>
                  ) : (
                    <span key={id}>{id} · 尚无成品</span>
                  ),
                )}
              </div>
            </details>
          </section>
        );
      })}
    </>
  );
}
export default function CV610Console() {
  const standalone = new URLSearchParams(location.search).has("standalone");
  const [groupDraft, setGroupDraft] = useState({
    us: "10000",
    iso: "400",
    au: false,
    ai: false,
  });
  const [page, P] = useState("devices"),
    [s, S] = useState<State | null>(null),
    [cfg, C] = useState<Settings | null>(null),
    [scope, setScope] = useState("");
  const [selected, Sel] = useState<string[]>([]),
    [view, V] = useState<string[]>([]),
    [err, E] = useState(""),
    [busy, B] = useState(false),
    [lost, L] = useState(false);
  const host = useRef<HTMLDivElement>(null),
    pending = useRef(false),
    revision = useRef(0),
    init = useRef(false);
  useProductionMotion(host, page);
  const owner = useRef(crypto.randomUUID()),
    mine = useRef(false);
  const [filter, setFilter] = useState(""),
    [onlySelected, showSelected] = useState(false);
  const [photo, setPhoto] = useState<"R" | "P" | "L">("R");
  const [pulse, setPulse] = useState(true);
  const [kind, setKind] = useState<"photo" | "video">("photo");
  useEffect(() => {
    if (!s?.locating || !mine.current) return;
    const token = owner.current;
    const keep = window.setInterval(() => {
      request("locate", { action: "keep", owner: token }).catch(() => {});
    }, 1800);
    const leave = () => {
      void fetch(api + "locate", {
        method: "POST",
        keepalive: true,
        headers: {
          "Content-Type": "application/json",
          "X-Action-Console": "1",
        },
        body: JSON.stringify({ action: "stop", owner: token }),
      }).catch(() => {});
    };
    window.addEventListener("pagehide", leave);
    return () => {
      clearInterval(keep);
      window.removeEventListener("pagehide", leave);
    };
  }, [s?.locating?.id]);
  const update = useCallback((v: State) => {
    S(v);
    L(false);
    if (!init.current) {
      init.current = true;
      C(v.settings);

      if (!["off", "idle"].includes(v.phase)) {
        P("capture");
      }
    }
  }, []);
  useEffect(() => {
    let alive = true,
      t = 0;
    async function tick() {
      const rev = revision.current;
      try {
        const v = await request("state");
        if (alive && rev === revision.current && !pending.current) update(v);
      } catch {
        if (alive) L(true);
      } finally {
        if (alive) t = window.setTimeout(tick, 850);
      }
    }
    tick();
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [update]);
  const config = () => ({ ...cfg!, beacon: false });
  async function run(path: string, body?: unknown, save = false) {
    if (pending.current) return;
    pending.current = true;
    revision.current++;
    B(true);
    E("");
    try {
      if (save) {
        const v = await request("settings", config());
        update(v);
        C(v.settings);
      }
      if (path !== "settings") {
        const v = await request(path, body === undefined ? null : body);
        update(v);
      }
      if (path === "discover") {
        V([]);
        Sel([]);
      }
      if (path === "array/listen") {
        setScope("");
        Sel([]);
      }
    } catch (e: any) {
      E(e.message);
    } finally {
      pending.current = false;
      revision.current++;
      B(false);
    }
  }
  if (!s || !cfg)
    return (
      <div className="cv-loading">
        {lost ? "无法连接本机服务，请检查启动窗口。" : "正在载入阵列控制台…"}
      </div>
    );
  const locked = !!s.locating || !!s.task || !["off", "idle"].includes(s.phase),
    disabled = busy || locked || lost;
  const rows = s.peers,
    ids = rows
      .filter((x) => selected.includes(x.id) && !x.busy)
      .map((x) => x.id);
  const hot = [...s.peers, ...s.devices].filter(
    (d, i, all) =>
      all.findIndex((a) => a.id === d.id) === i &&
      d.temperature &&
      d.temperature.state !== "normal",
  );
  const tempLabel = (d: Device) => {
    if (s.locating) return "查找期间暂停读温";
    const t = d.temperature;
    if (!t)
      return d.protected ? "等待主控温度 · 请检查 UDP 9861" : "暂无主控温度";
    const status = {
      normal: "正常",
      warning: "高温预警",
      cooling: "保护中，等待降温",
      fault: "测温异常",
    }[t.state];
    return (
      "主控 " +
      (t.c === null ? "未读到" : t.c.toFixed(1) + " °C") +
      " · " +
      status
    );
  };
  const supports = (k: Profile) =>
    ids.every((id) => rows.find((x) => x.id === id)?.profiles?.includes(k));
  const can = ids.length > 0 && !disabled,
    armed = s.peers.filter((p) => p.active).length;
  const patch = (v: Partial<Settings>) => C({ ...cfg, ...v });

  const title = pages.find((x) => x[0] === page)![1];
  const phaseText =
    s.phase === "idle" && rows.length ? "已连接 · 待拍摄" : phases[s.phase];
  const action = (op: string) => run("array/" + op);
  const video = s.armed_mode ? s.armed_mode === "V" : kind === "video";
  const store = (s.active_transfer || cfg.transfer) === "store";
  const mode = video ? "V" : s.armed_mode || photo;
  const targets = rows.filter(
    (r) => r.active || (!armed && ids.includes(r.id)),
  );
  const visible = rows.filter(
    (r) =>
      (!onlySelected || ids.includes(r.id) || r.active) &&
      [r.id, r.ip, cfg.aliases[r.id]]
        .join(" ")
        .toLowerCase()
        .includes(filter.trim().toLowerCase()),
  );
  const caps = targets.filter((r) => r.capacity);
  const percent = Math.max(
    0,
    ...caps.map((r) => (100 * (r.used || 0)) / r.capacity!),
  );
  const seconds =
    caps.length && cfg.rate > 0
      ? Math.min(
          ...caps.map(
            (r) =>
              (Math.max(0, 0.85 * r.capacity! - (r.used || 0)) * 8) /
              (cfg.rate * 1000000),
          ),
        )
      : 0;
  const problem = !ids.length
    ? "请先勾选机位"
    : !cfg.project.trim()
      ? "请填写项目组名称"
      : !cfg.folder.trim()
        ? "请选择保存目录"
        : video &&
            (!Number.isInteger(cfg.rate) || cfg.rate < 4 || cfg.rate > 80)
          ? "码率请输入 4–80 的整数"
          : video && targets.some((r) => cfg.rate > (r.max_rate || 65))
            ? "部分机位仅支持到 65 Mbps"
            : video && !supports(cfg.profile)
              ? "部分机位不支持该录像规格"
              : video && store && targets.some((r) => !r.store)
                ? "所选机位需升级到支持暂存的固件"
                : mode === "R" && targets.some((r) => !r.raw)
                  ? "部分机位不支持 RAW"
                  : mode === "L" && targets.some((r) => !r.yuv)
                    ? "部分机位不支持 YUV"
                    : "";
  const exposure =
    rows.length && !s.locating ? (
      <Exposure
        groupDraft={groupDraft}
        setGroupDraft={setGroupDraft}
        rows={rows}
        scope={scope}
        pick={setScope}
        names={cfg.aliases}
        ids={ids}
        fast={video && cfg.profile.endsWith("60")}
        disabled={
          busy || lost || !!s.task || !["idle", "ready"].includes(s.phase)
        }
        send={(body) => run("exposure", body)}
      />
    ) : null;
  const monitor = s.locating ? null : (
    <>
      <div className="cv-bar">
        <button
          className="btn"
          disabled={!ids.length}
          onClick={() => V([...ids])}
        >
          <Eye size={15} />
          实时查看选中机位 · {ids.length}
        </button>
        {view.length > 0 && (
          <button className="btn" onClick={() => V([])}>
            停止监看
          </button>
        )}
      </div>
      {view.length > 0 && (
        <Monitor
          key={view.join(",")}
          stream={view.every((id) => rows.some((r) => r.id === id && r.native))}
          ids={view}
          names={cfg.aliases}
          active={s.peers.filter((p) => p.active).map((p) => p.id)}
          close={() => V([])}
        />
      )}
    </>
  );
  const selection = (
    <section className="panel ac-fleet">
      <div className="cv-bar">
        <h2>
          机位{" "}
          <small>
            已选 {armed || ids.length} / {rows.length}
          </small>
        </h2>
        <input
          className="ac-find"
          type="search"
          placeholder="搜索名称或 IP"
          aria-label="搜索机位"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        <label>
          <input
            type="checkbox"
            checked={onlySelected}
            onChange={(e) => showSelected(e.target.checked)}
          />{" "}
          已选
        </label>

        <button
          className="btn"
          disabled={disabled || !rows.length}
          onClick={() =>
            Sel(
              ids.length === rows.filter((x) => !x.busy).length
                ? []
                : rows.filter((x) => !x.busy).map((x) => x.id),
            )
          }
        >
          {ids.length && ids.length === rows.filter((x) => !x.busy).length
            ? "取消全选"
            : "全选可用"}
        </button>
      </div>
      {!rows.length && <p className="cv-hint">请启动接收并等待机位连接。</p>}
      {!!rows.length && !visible.length && (
        <p>
          没有匹配的机位。
          <button
            className="btn"
            onClick={() => {
              setFilter("");
              showSelected(false);
            }}
          >
            清除筛选
          </button>
        </p>
      )}
      {(filter || onlySelected) && (
        <small>仅筛选显示。全选、拍摄及整组曝光仍作用于完整选择范围。</small>
      )}
      <div className="cv-devices">
        {visible.map((d) => (
          <div
            key={d.id}
            className={
              "device-option cv-device " +
              (ids.includes(d.id) || d.active ? "selected" : "")
            }
          >
            <label>
              <input
                type="checkbox"
                disabled={disabled || d.busy}
                checked={ids.includes(d.id) || !!d.active}
                onChange={(e) =>
                  Sel(
                    e.target.checked
                      ? [...selected, d.id]
                      : selected.filter((x) => x !== d.id),
                  )
                }
              />
              <span>
                <strong>{cfg.aliases[d.id] || d.id}</strong>
                <small>
                  {d.ip} · {d.firmware || "ArrayCapture"}
                  {d.busy ? " · 忙碌" : ""}
                </small>
                <small
                  className={
                    "cv-heat " + (s.locating ? "" : d.temperature?.state || "")
                  }
                >
                  {tempLabel(d)}
                </small>
                {!!d.capacity && (
                  <small>
                    DDR {d.capacity / 1048576} MiB{" "}
                    {store
                      ? " · 已用 " +
                        ((d.used || 0) / 1048576).toFixed(1) +
                        " MiB"
                      : ""}
                  </small>
                )}
                {d.exposure?.sleeping ? (
                  <small>待机 · 成像已关闭</small>
                ) : (
                  d.exposure && (
                    <small>
                      实测 {d.exposure.actual_us} µs · ISO{" "}
                      {d.exposure.actual_iso}
                    </small>
                  )
                )}
              </span>
            </label>
            <div className="ac-tools">
              <button
                className="btn"
                disabled={!d.native || !d.exposure || !!s.locating}
                onClick={() => {
                  setScope(d.id);
                  requestAnimationFrame(() =>
                    document
                      .getElementById("cv-exposure")
                      ?.scrollIntoView({ block: "center" }),
                  );
                }}
              >
                单机微调
              </button>
              {page === "devices" && (
                <>
                  <button
                    className="btn"
                    disabled={disabled}
                    onClick={() => {
                      mine.current = true;
                      run("locate", {
                        action: "start",
                        id: d.id,
                        owner: owner.current,
                        pulse,
                      });
                    }}
                  >
                    查找
                  </button>
                  <button
                    disabled={!!s.locating}
                    className="btn"
                    onClick={() =>
                      V(view.length === 1 && view[0] === d.id ? [] : [d.id])
                    }
                  >
                    <Eye size={14} />
                    {view.length === 1 && view[0] === d.id
                      ? "关闭监看"
                      : "预览"}
                  </button>
                </>
              )}
            </div>
            <details className="ac-info">
              <summary>机位详情{page === "devices" ? "与命名" : ""}</summary>
              <small>
                {d.id} · 启动后最高 {d.temperature?.peak?.toFixed(1) ?? "—"} °C
              </small>
              {page === "devices" && (
                <label>
                  机位名称
                  <input
                    aria-label={d.id + " 机位名称"}
                    disabled={disabled}
                    placeholder={d.id}
                    value={cfg.aliases[d.id] || ""}
                    onChange={(e) =>
                      patch({
                        aliases: { ...cfg.aliases, [d.id]: e.target.value },
                      })
                    }
                  />
                </label>
              )}
            </details>
          </div>
        ))}
      </div>
      {rows.length > 0 && page === "devices" && (
        <div className="cv-bar">
          <button
            className="btn"
            disabled={disabled}
            onClick={() => run("settings", undefined, true)}
          >
            保存机位名称
          </button>
          <label>
            <input
              type="checkbox"
              checked={pulse}
              disabled={disabled}
              onChange={(e) => setPulse(e.target.checked)}
            />
            查找时双闪
          </label>
          <button
            className="btn primary"
            onClick={() => {
              P("capture");
            }}
          >
            进入同步采集
            <ChevronRight size={14} />
          </button>
        </div>
      )}
    </section>
  );
  return (
    <div ref={host} className="shell production cv-shell">
      <aside>
        <a
          className="brand"
          href={standalone ? "?cv610=1&standalone=1" : "?cv610=1"}
        >
          <span className="brand-icon">
            <Camera />
          </span>
          <div>
            ACTION<span>CAPTURE CONSOLE</span>
          </div>
        </a>
        <div className="workspace">CV610 相机阵列</div>
        <nav>
          {pages.map(([key, name, Icon]) => (
            <button
              key={key}
              aria-current={page === key ? "page" : undefined}
              className={page === key ? "active" : ""}
              onClick={() => {
                P(key);
              }}
            >
              <Icon size={18} />
              {name}
              {page === key && <ChevronRight size={15} />}
            </button>
          ))}
        </nav>
        <div className="side-bottom">
          {standalone && (
            <button
              className="btn"
              disabled={
                disabled || s.phase !== "off" || !!s.legacy_targets.length
              }
              onClick={async () => {
                if (
                  !window.confirm(
                    "退出本机控制服务？下次可双击启动程序重新打开。",
                  )
                )
                  return;
                try {
                  await request("exit", null);
                  location.replace("about:blank");
                } catch (e: any) {
                  E(e.message);
                }
              }}
            >
              退出本机服务
            </button>
          )}
          {!standalone && (
            <a className="cv-entry" href="/">
              <ArrowLeft size={15} />
              返回 DJI 控制台
            </a>
          )}
          <div className="privacy">
            <i className={"dot " + (!lost ? "on" : "")} />
            {lost ? "服务断开" : "本机服务已连接"}
          </div>
          <small>
            Hi3516CV610 · SC835HAI
            <br />
            3DGS / 4DGS
          </small>
        </div>
      </aside>
      <main>
        <header>
          <span>Action Console　/　CV610 阵列</span>
          <span className="cv-tag">
            <Radio size={14} />
            {phaseText}
          </span>
        </header>
        <div className="content">
          <div className="ac-top">
            <h1>{title}</h1>
            <div className="ac-counts">
              <span>
                在线 <b>{rows.length}</b>
              </span>
              <span>
                已选 <b>{armed || ids.length}</b>
              </span>
              <span>
                温度预警 <b>{hot.length}</b>
              </span>
              <span>
                拍摄组 <b>{s.groups.length}</b>
              </span>
            </div>
          </div>
          {lost && (
            <div className="alert" role="alert">
              本机服务已断开，正在重新连接。
            </div>
          )}
          {!s.locating && hot.length > 0 && (
            <div className="alert cv-heat-alert" role="alert">
              {hot.map((d) => (
                <div key={d.id}>
                  {cfg.aliases[d.id] || d.id} · {d.ip} · {tempLabel(d)}
                </div>
              ))}
              <div>请检查通风和散热。保护触发后，确认降温并检查拍摄组。</div>
            </div>
          )}
          {err && (
            <div className="alert" role="alert">
              {err}
              <button onClick={() => E("")}>关闭</button>
            </div>
          )}
          {(s.task || s.message || locked) && (
            <div className="cv-status" role="status">
              {s.task || s.message || phaseText}
              {s.task === "拍照与回传" ? " · 已收 " + s.received + " 张" : ""}
              {page !== "capture" && locked && !s.locating && (
                <button className="btn" onClick={() => P("capture")}>
                  查看采集
                </button>
              )}
            </div>
          )}
          {s.locating && (
            <section className="cv-locate" role="status">
              <span
                className={"cv-signal " + (s.locating.on ? "on" : "")}
              ></span>
              <div>
                <strong>
                  正在查找 {cfg.aliases[s.locating.id] || s.locating.id} ·{" "}
                  {s.locating.ip}
                </strong>
                <div>
                  {s.locating.pulse ? "双闪节奏" : "持续收发"} · 已收{" "}
                  {s.locating.frames} 次，共{" "}
                  {(s.locating.bytes / 1048576).toFixed(2)} MiB
                </div>
                <small>
                  其他机位暂停预览、轮询和新版连接保活。请找重复双闪或持续闪动的活动灯。局域网广播仍可能造成零星闪烁。
                </small>
              </div>
              <button
                className="btn primary"
                onClick={() => run("locate", { action: "stop" })}
              >
                停止查找
              </button>
            </section>
          )}

          <div className="cv-page" key={page}>
            {page === "devices" && (
              <>
                <section className="panel ac-network">
                  <div className="cv-bar">
                    <Radio size={17} />
                    <strong>
                      {s.phase === "off" ? "接收未启动" : "正在接收"}
                    </strong>
                    <span>
                      {cfg.bind} · {cfg.port}
                    </span>
                    <button
                      className={"btn " + (s.phase === "off" ? "primary" : "")}
                      disabled={disabled}
                      onClick={() =>
                        s.phase === "off"
                          ? run("array/listen", undefined, true)
                          : action("close")
                      }
                    >
                      {s.phase === "off" ? "启动接收" : "关闭接收"}
                    </button>
                  </div>
                  <details>
                    <summary>网络设置与待机说明</summary>
                    <div className="cv-bar">
                      <label>
                        电脑网卡 IPv4{" "}
                        <input
                          value={cfg.bind}
                          disabled={disabled || s.phase !== "off"}
                          onChange={(e) => patch({ bind: e.target.value })}
                        />
                      </label>
                      <label>
                        端口{" "}
                        <input
                          className="cv-num"
                          type="number"
                          min={1024}
                          max={65535}
                          value={cfg.port}
                          disabled={disabled || s.phase !== "off"}
                          onChange={(e) => patch({ port: +e.target.value })}
                        />
                      </label>
                      <button
                        className="btn"
                        disabled={disabled || s.phase !== "off"}
                        onClick={() => run("settings", undefined, true)}
                      >
                        保存设置
                      </button>
                    </div>
                    <p>
                      关闭接收后可修改网卡和端口。相机主动连接，预览或预备拍摄才会唤醒成像。80
                      °C 预警，90 °C 停拍，降至 75 °C 或以下持续 30 秒解锁。
                    </p>
                  </details>
                </section>
                {selection}
                <div className="ac-work">
                  <div className="ac-primary">{monitor}</div>
                  <div>{exposure}</div>
                </div>
              </>
            )}
            {page === "studio" && s.studio && (
              <>
                {selection}
                <Studio
                  data={s.studio}
                  ids={ids}
                  peers={s.peers}
                  groups={s.groups}
                  rate={cfg.rate}
                  profile={cfg.profile}
                  phase={s.phase}
                  disabled={disabled}
                  run={run}
                />
              </>
            )}
            {page === "capture" && s.studio && (
              <SyncPanel value={s.studio.sync} />
            )}
            {page === "capture" && (
              <div className="ac-work ac-shoot">
                <div className="ac-primary">
                  {selection}
                  {monitor}
                  {exposure}
                </div>
                <section className="panel ac-settings">
                  <div className="cv-bar">
                    <h2>拍摄设置</h2>
                    <span className="cv-tag">电脑主时钟</span>
                  </div>
                  <div className="cv-fields cv-project">
                    <label>
                      项目组名称
                      <input
                        value={cfg.project}
                        disabled={disabled}
                        onChange={(e) => patch({ project: e.target.value })}
                      />
                    </label>
                    <label>
                      电脑保存目录
                      <input
                        value={cfg.folder}
                        disabled={disabled}
                        onChange={(e) => patch({ folder: e.target.value })}
                      />
                    </label>
                  </div>

                  <>
                    <div
                      className="cv-bar cv-mode"
                      role="group"
                      aria-label="拍摄模式"
                    >
                      <button
                        className={"btn " + (!video ? "primary" : "")}
                        aria-pressed={!video}
                        disabled={disabled}
                        onClick={() => setKind("photo")}
                      >
                        <Photo size={17} />
                        照片模式
                      </button>
                      <button
                        className={"btn " + (video ? "primary" : "")}
                        aria-pressed={video}
                        disabled={disabled}
                        onClick={() => setKind("video")}
                      >
                        <Video size={17} />
                        视频模式
                      </button>
                    </div>
                    <div
                      key={video ? "video" : "photo"}
                      className="cv-mode-content"
                    >
                      {video ? (
                        <>
                          <h3>传输方式</h3>
                          <div
                            className="ac-segment"
                            role="group"
                            aria-label="录像传输方式"
                          >
                            <button
                              className="btn"
                              aria-pressed={!store}
                              disabled={disabled}
                              onClick={() => patch({ transfer: "stream" })}
                            >
                              实时拉流
                            </button>
                            <button
                              className="btn"
                              aria-pressed={store}
                              disabled={disabled}
                              onClick={() => patch({ transfer: "store" })}
                            >
                              内存暂存
                            </button>
                          </div>
                          <p className="ac-note">
                            {store
                              ? "短录到相机 DDR，停止后上传。任一机位达到 85% 时整组停录。请保持连接和供电。"
                              : "边录边传到电脑，DDR 自动缓冲网络波动。适合长录。"}
                          </p>
                          <h3>录像规格</h3>
                          <div className="cv-bar" aria-label="录像规格">
                            {(Object.keys(formats) as Profile[]).map((k) => (
                              <button
                                key={k}
                                className={
                                  "btn " + (cfg.profile === k ? "primary" : "")
                                }
                                aria-pressed={cfg.profile === k}
                                disabled={disabled || !supports(k)}
                                onClick={() => patch({ profile: k })}
                              >
                                {formats[k]}
                              </button>
                            ))}
                          </div>
                          {cfg.profile.startsWith("4k26") && (
                            <p className="ae-warn">
                              试验档仅供支持的机位短拍。26 fps
                              时间码需确认后期软件兼容性，长录或混合机位请用
                              4K25。
                            </p>
                          )}
                          <p>
                            {cfg.profile.endsWith("60")
                              ? "中心裁切 · 请在预备后核对构图"
                              : "全幅"}{" "}
                            · 相机硬编{" "}
                            {cfg.profile === "1440p60" ||
                            cfg.profile === "4k26avc"
                              ? "H.264"
                              : "H.265"}
                          </p>
                          <div className="cv-bar">
                            <label>
                              关键帧间隔{" "}
                              <select
                                className="pro-select"
                                value={cfg.gop || 1}
                                disabled={disabled}
                                onChange={(e) =>
                                  patch({ gop: +e.target.value })
                                }
                              >
                                {[1, 2, 3, 4].map((n) => (
                                  <option key={n} value={n}>
                                    {n} 秒
                                  </option>
                                ))}
                              </select>
                            </label>
                            <label>
                              单机 Mbps
                              <input
                                className="cv-num"
                                type="number"
                                min={4}
                                max={80}
                                value={cfg.rate}
                                disabled={disabled}
                                onChange={(e) =>
                                  patch({ rate: +e.target.value })
                                }
                              />
                            </label>
                            {[40, 55, 65, 80].map((rate) => (
                              <button
                                key={rate}
                                className={
                                  "btn " + (cfg.rate === rate ? "primary" : "")
                                }
                                disabled={disabled}
                                onClick={() => patch({ rate })}
                              >
                                {rate} Mbps
                              </button>
                            ))}
                            <label>
                              <input
                                type="checkbox"
                                checked={cfg.keep}
                                disabled={disabled}
                                onChange={(e) =>
                                  patch({ keep: e.target.checked })
                                }
                              />
                              归档后保留原始码流
                            </label>
                          </div>
                          {cfg.rate > 65 && (
                            <p className="ae-warn">
                              高码率会缩短暂存时间。百兆网口实时回传时请减少预览，避免并发传输文件。
                            </p>
                          )}
                          <small>
                            整组约{" "}
                            {(
                              (armed || ids.length) *
                              cfg.rate *
                              0.0075
                            ).toFixed(2)}{" "}
                            GB / 分钟 · MOV 含 UTC 时间码
                          </small>
                          {caps.length > 0 && (
                            <div className="ac-meter">
                              <strong>
                                {store
                                  ? "暂存最高占用 " + percent.toFixed(1) + "%"
                                  : "实时回传 · DDR 缓冲"}
                              </strong>
                              {store && (
                                <progress
                                  aria-label="最高暂存占用"
                                  value={percent}
                                  max={100}
                                />
                              )}
                              <small>
                                最小容量{" "}
                                {Math.min(...caps.map((r) => r.capacity!)) /
                                  1048576}{" "}
                                MiB
                                {store &&
                                ["ready", "recording"].includes(s.phase)
                                  ? " · 按目标码率约剩 " +
                                    seconds.toFixed(1) +
                                    " 秒"
                                  : ""}
                              </small>
                            </div>
                          )}
                        </>
                      ) : (
                        <>
                          <h3>照片格式 · 3840 × 2160</h3>
                          <div
                            className="ac-formats"
                            role="group"
                            aria-label="照片格式"
                          >
                            {(
                              [
                                [
                                  "R",
                                  "传感器 RAW",
                                  "10 位 Bayer · 原始数据和 DNG",
                                ],
                                ["P", "高画质 JPEG", "相机处理 · 质量 97"],
                                ["L", "YUV + PNG", "保留 ISP 输出 · 8 位"],
                              ] as const
                            ).map(([id, label, desc]) => (
                              <button
                                key={id}
                                className="btn"
                                aria-pressed={mode === id}
                                disabled={disabled}
                                onClick={() => setPhoto(id)}
                              >
                                <strong>{label}</strong>
                                <small>{desc}</small>
                              </button>
                            ))}
                          </div>
                          <p>
                            触发后读取新的全分辨率图像。预备期间相机保持唤醒。
                          </p>
                        </>
                      )}
                    </div>
                  </>
                </section>
                <section className="ac-dock" aria-label="拍摄操作">
                  <div>
                    <strong>
                      {s.task || phaseText} · {armed || ids.length} 台
                    </strong>
                    <small>
                      {s.phase === "idle" || s.phase === "off"
                        ? problem || "先预备，待全部机位就绪后同步触发"
                        : s.phase === "ready"
                          ? "可微调曝光。暂时不用请取消预备。"
                          : s.phase === "recording"
                            ? store
                              ? "正在写入相机内存 · 最高占用 " +
                                percent.toFixed(1) +
                                "%"
                              : "正在回传电脑"
                            : "请保持相机和控制台连接"}
                    </small>
                  </div>
                  <div className="cv-bar">
                    {["off", "idle"].includes(s.phase) && (
                      <button
                        className="btn primary"
                        disabled={!can || !!problem}
                        onClick={() => run("array/arm", { ids, mode }, true)}
                      >
                        {video ? <Video size={17} /> : <Photo size={17} />}
                        {video
                          ? "预备录像"
                          : mode === "R"
                            ? "预备 RAW 拍照"
                            : mode === "L"
                              ? "预备 YUV 拍照"
                              : "预备 JPEG 拍照"}
                      </button>
                    )}
                    {s.phase === "ready" && (
                      <>
                        <button
                          className="btn"
                          disabled={busy || !!s.task}
                          onClick={() => action("cancel")}
                        >
                          取消预备
                        </button>
                        <button
                          className="btn primary"
                          disabled={busy || lost || !!s.task}
                          onClick={() => action("go")}
                        >
                          <Play size={16} />
                          {video
                            ? "同步开始录像"
                            : mode === "R"
                              ? "同步拍摄 RAW"
                              : mode === "L"
                                ? "同步采集原帧"
                                : "同步触发"}
                        </button>
                      </>
                    )}
                    {s.phase === "recording" && (
                      <button
                        className="btn record"
                        disabled={busy || lost}
                        onClick={() => action("stop")}
                      >
                        <Square size={15} />
                        停止并归档
                      </button>
                    )}
                  </div>
                </section>
              </div>
            )}
            {page === "groups" && (
              <Groups groups={s.groups} run={run} disabled={disabled} />
            )}
          </div>
        </div>
      </main>
    </div>
  );
}
