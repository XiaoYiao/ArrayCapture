import React, { useState } from "react";
import { SlidersHorizontal, Send } from "lucide-react";
import "./cv610-exposure.css";

export type Reading = {
  us: number;
  iso: number;
  sleeping?: boolean;
  actual_us: number | null;
  actual_iso: number | null;
  limit_us: number;
  analog: number;
  digital: number;
  isp_gain: number;
};
type Row = {
  id: string;
  ip: string;
  native?: boolean;
  exposure?: Reading | null;
  exposure_error?: string;
};
type Draft = { us: string; iso: string; au: boolean; ai: boolean };
type Props = {
  groupDraft: Draft;
  setGroupDraft: React.Dispatch<React.SetStateAction<Draft>>;
  rows: Row[];
  ids: string[];
  scope: string;
  pick: (id: string) => void;
  names: Record<string, string>;
  disabled: boolean;
  send: (body: { ids: string[]; us: number; iso: number }) => void;
  fast: boolean;
};
export const shutter = (us: number) =>
  us
    ? "1/" +
      (1000000 / us).toFixed(us > 15000 ? 1 : 0).replace(/\.0$/, "") +
      " s"
    : "自动";
const speeds = [
  30, 40, 50, 60, 80, 100, 120, 125, 160, 200, 250, 320, 400, 500, 640, 800,
  1000, 1250, 1600, 2000, 4000, 8000,
];
const gains = [
  100, 125, 160, 200, 250, 320, 400, 500, 640, 800, 1000, 1250, 1600, 2000,
  2500, 3200, 4000, 5000, 6400,
];
function Field({
  title,
  unit,
  value,
  auto,
  set,
  toggle,
  presets,
  min,
  max,
  step,
}: {
  title: string;
  unit: string;
  value: string;
  auto: boolean;
  set: (v: string) => void;
  toggle: (v: boolean) => void;
  presets: number[];
  min: number;
  max: number;
  step: number;
}) {
  const n = Number(value);
  const change = (v: number) => {
    toggle(false);
    set(String(Math.max(min, Math.min(max, Math.round(v)))));
  };
  const isTime = unit === "µs";
  return (
    <div className="ae-field">
      <div className="ae-head">
        <strong>{title}</strong>
        <label>
          <input
            type="checkbox"
            aria-label={title + "自动"}
            checked={auto}
            onChange={(e) => toggle(e.target.checked)}
          />{" "}
          自动
        </label>
      </div>
      <div className="ae-controls">
        <select
          aria-label={title + "常用档位"}
          value={!auto && presets.includes(n) ? n : ""}
          onChange={(e) => change(Number(e.target.value))}
        >
          <option value="" disabled>
            {auto ? "自动" : isTime && n > 0 ? shutter(n) : "自定义"}
          </option>
          {presets.map((x) => (
            <option key={x} value={x}>
              {isTime ? shutter(x) : "ISO " + x}
            </option>
          ))}
        </select>
        <div className="ae-step">
          <button
            className="btn"
            aria-label={"降低" + title}
            onClick={() => change(n - step)}
          >
            −
          </button>
          <label>
            <input
              aria-label={title + "数值"}
              type="number"
              min={min}
              max={max}
              step="1"
              value={value}
              onChange={(e) => {
                toggle(false);
                set(e.target.value);
              }}
            />
            <span>{unit}</span>
          </label>
          <button
            className="btn"
            aria-label={"提高" + title}
            onClick={() => change(n + step)}
          >
            +
          </button>
        </div>
      </div>
      <small>
        {isTime
          ? "100–39,840 µs，每次微调 100 µs"
          : "100–6,400，每次微调 10。实际 ISO 由相机回读"}
      </small>
    </div>
  );
}
function Editor({
  rows,
  ids,
  scope,
  names,
  disabled,
  send,
  fast,
  groupDraft,
  setGroupDraft,
}: Props) {
  const first = rows.find((r) => r.id === scope)?.exposure;
  const [single, setSingle] = useState<Draft>(() => ({
    us: String(
      first?.us || Math.max(100, Math.min(first?.actual_us || 10000, 39840)),
    ),
    iso: String(
      first?.iso || Math.max(100, Math.min(first?.actual_iso || 400, 6400)),
    ),
    au: first?.us === 0,
    ai: first?.iso === 0,
  }));
  const { us, iso, au, ai } = scope ? single : groupDraft;
  const change = (values: Partial<Draft>) =>
    (scope ? setSingle : setGroupDraft)((prev) => ({ ...prev, ...values }));
  const U = (us: string) => change({ us }),
    I = (iso: string) => change({ iso }),
    A = (au: boolean) => change({ au }),
    B = (ai: boolean) => change({ ai });
  const target = scope ? [scope] : ids;
  const list = rows.filter((r) => target.includes(r.id));
  const u = au ? 0 : Number(us),
    i = ai ? 0 : Number(iso);
  const valid =
    (au || (Number.isInteger(u) && u >= 100 && u <= 39840)) &&
    (ai || (Number.isInteger(i) && i >= 100 && i <= 6400));
  const ready =
    !disabled &&
    target.length > 0 &&
    list.length === target.length &&
    list.every((r) => r.native && r.exposure);
  return (
    <div className="ae-body">
      <fieldset disabled={disabled}>
        <div className="ae-grid">
          <Field
            title="快门"
            unit="µs"
            value={us}
            auto={au}
            set={U}
            toggle={A}
            presets={speeds.map((x) => Math.round(1e6 / x))}
            min={100}
            max={39840}
            step={100}
          />
          <Field
            title="ISO"
            unit="ISO"
            value={iso}
            auto={ai}
            set={I}
            toggle={B}
            presets={gains}
            min={100}
            max={6400}
            step={10}
          />
        </div>
      </fieldset>
      {(!valid ||
        (u > 16506 &&
          (fast || list.some((r) => (r.exposure?.limit_us || 40000) < u)))) && (
        <p className="ae-warn">
          {!valid
            ? "请检查快门和 ISO 范围。"
            : "60 fps 时快门最长约 16.5 ms。相机会临时缩短曝光，回到 4K 后沿用原设定。"}
        </p>
      )}
      <div className="cv-bar">
        <button
          className="btn primary"
          disabled={!ready || !valid}
          onClick={() => send({ ids: target, us: u, iso: i })}
        >
          <Send size={15} />
          {scope ? "仅发送到本机位" : "发送到选中机位 · " + target.length}
        </button>
        <button
          className="btn"
          disabled={!ready}
          onClick={() => {
            A(true);
            B(true);
            send({ ids: target, us: 0, iso: 0 });
          }}
        >
          恢复自动曝光
        </button>
        <small>
          {scope
            ? "仅调整 " + (names[scope] || scope) + " · " + list[0]?.ip
            : "整组发送会覆盖所选机位的单机设置"}
          。相机保存设置，重启后沿用。
        </small>
      </div>
      {list.length > 0 && (
        <div className="ae-list">
          {list.map((r) => (
            <div key={r.id}>
              <strong>{names[r.id] || r.id}</strong>
              <span>{r.ip}</span>
              {r.exposure ? (
                <>
                  <span>
                    设定　{shutter(r.exposure.us)} · ISO{" "}
                    {r.exposure.iso || "自动"}
                  </span>
                  {r.exposure.sleeping ? (
                    <span>待机 · 唤醒后读取实际值</span>
                  ) : (
                    <span>
                      实测　{r.exposure.actual_us} µs · ISO{" "}
                      {r.exposure.actual_iso}
                    </span>
                  )}
                </>
              ) : (
                <span>等待曝光回读</span>
              )}
              {r.exposure_error && (
                <span className="ae-warn">
                  上次发送未确认 · {r.exposure_error}
                </span>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
export default function Exposure(props: Props) {
  const { rows, scope, pick, names } = props;
  return (
    <section className="panel ae-panel" id="cv-exposure">
      <div className="cv-bar">
        <h2>
          <SlidersHorizontal size={17} /> 快门与 ISO
        </h2>
        <label>
          发送范围　
          <select
            aria-label="曝光发送范围"
            value={scope}
            onChange={(e) => pick(e.target.value)}
          >
            <option value="">勾选的机位</option>
            {scope && !rows.some((r) => r.id === scope) && (
              <option value={scope}>{scope} · 已断开</option>
            )}
            {rows.map((r) => (
              <option
                key={r.id}
                value={r.id}
                disabled={!r.native || !r.exposure}
              >
                {names[r.id] || r.id} · {r.ip}
              </option>
            ))}
          </select>
        </label>
      </div>
      {scope && !rows.find((r) => r.id === scope)?.exposure ? (
        <p>等待该机位回读曝光。也可切回勾选的机位。</p>
      ) : (
        <Editor key={scope || "group"} {...props} />
      )}
    </section>
  );
}
