import { scopes } from "./scopes";
import React, { useEffect, useRef, useState } from "react";
import { Maximize, Minimize, ScanLine, Grid3X3 } from "lucide-react";
import "./cv610-monitor.css";
import { previewTimecode } from "./previewTimecode";

type Props = {
  stream: boolean;
  ids: string[];
  names: Record<string, string>;
  active: string[];
  close: () => void;
};
type Options = {
  hist: boolean;
  zebra: boolean;
  zoom: number;
  grid: boolean;
  edges: boolean;
  full: boolean;
  reticle: boolean;
};
type Point = { x: number; y: number };

// The score measures local luma gradients before the overlay. Compare the same
// patch on the same camera, stream, exposure and subject while turning the lens.
function detail(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  edges: boolean,
) {
  const data = ctx.getImageData(x, y, w, h),
    p = data.data,
    l = new Uint8Array(w * h);
  for (let i = 0; i < l.length; i++)
    l[i] = (77 * p[i * 4] + 150 * p[i * 4 + 1] + 29 * p[i * 4 + 2]) >> 8;
  let sum = 0;
  for (let j = 1; j < h - 1; j++)
    for (let k = 1; k < w - 1; k++) {
      const i = j * w + k,
        g = Math.abs(l[i - 1] - l[i + 1]) + Math.abs(l[i - w] - l[i + w]);
      sum += g;
      if (edges && g > 42) {
        p[i * 4] = 64;
        p[i * 4 + 1] = 255;
        p[i * 4 + 2] = 117;
      }
    }
  if (edges) ctx.putImageData(data, x, y);
  return sum / Math.max(1, (w - 2) * (h - 2));
}

function Tile({
  id,
  name,
  large,
  stream,
  active,
  opts,
  open,
}: {
  id: string;
  name: string;
  large: boolean;
  stream: boolean;
  active: boolean;
  opts: Options;
  open: () => void;
}) {
  const host = useRef<HTMLDivElement>(null),
    canvas = useRef<HTMLCanvasElement>(null),
    image = useRef<ImageBitmap | null>(null);
  const center = useRef<Point>({ x: 0.5, y: 0.5 }),
    transform = useRef({ x: 0, y: 0, w: 1, h: 1 }),
    drag = useRef<(Point & { origin: Point }) | null>(null);
  const [info, setInfo] = useState("正在连接"),
    [bad, setBad] = useState(false),
    [score, setScore] = useState(0);
  const [code, setCode] = useState<ReturnType<typeof previewTimecode> | null>(
    null,
  );
  const full = large && opts.full && !active;
  const draw = useRef(() => {});
  draw.current = () => {
    const c = canvas.current,
      im = image.current;
    if (!c || !im || !c.clientWidth || !c.clientHeight) return;
    const d = window.devicePixelRatio || 1,
      w = Math.round(c.clientWidth * d),
      h = Math.round(c.clientHeight * d);
    if (c.width !== w) c.width = w;
    if (c.height !== h) c.height = h;
    const ctx = c.getContext("2d", { willReadFrequently: true });
    if (!ctx) return;
    const scale =
      large && opts.zoom ? opts.zoom : Math.min(w / im.width, h / im.height);
    const iw = im.width * scale,
      ih = im.height * scale;
    const pos = (box: number, size: number, f: number) =>
      size <= box
        ? (box - size) / 2
        : Math.max(box - size, Math.min(0, box / 2 - size * f));
    const x = Math.round(pos(w, iw, center.current.x)),
      y = Math.round(pos(h, ih, center.current.y));
    transform.current = { x, y, w: iw, h: ih };
    ctx.fillStyle = "#090d0c";
    ctx.fillRect(0, 0, w, h);
    ctx.imageSmoothingEnabled = scale < 1;
    ctx.drawImage(im, x, y, iw, ih);
    if (!large) return;
    if (opts.grid) {
      ctx.strokeStyle = "rgba(255,255,255,.55)";
      ctx.lineWidth = d;
      ctx.beginPath();
      for (const k of [1 / 3, 2 / 3]) {
        ctx.moveTo(x + iw * k, y);
        ctx.lineTo(x + iw * k, y + ih);
        ctx.moveTo(x, y + ih * k);
        ctx.lineTo(x + iw, y + ih * k);
      }
      ctx.stroke();
    }
    const size = Math.max(
      4,
      Math.round(Math.min(180 * d, w * 0.44, h * 0.54, iw, ih)),
    );
    const clamp = (v: number, lo: number, hi: number) =>
      Math.round(Math.min(hi, Math.max(lo, v)));
    const bx = clamp(
        x + iw * center.current.x - size / 2,
        Math.max(x, 0),
        Math.min(x + iw, w) - size,
      ),
      by = clamp(
        y + ih * center.current.y - size / 2,
        Math.max(y, 0),
        Math.min(y + ih, h) - size,
      );
    // Restore clean image pixels under the focus patch before measuring.
    ctx.save();
    ctx.beginPath();
    ctx.rect(bx, by, size, size);
    ctx.clip();
    ctx.drawImage(im, x, y, iw, ih);
    ctx.restore();
    setScore(detail(ctx, bx, by, size, size, opts.edges));
    if (opts.hist || opts.zebra)
      scopes(ctx, im, x, y, iw, ih, d, opts.zebra, opts.hist);
    if (opts.reticle) {
      ctx.strokeStyle = "#d7fcb3";
      ctx.lineWidth = 1.4 * d;
      ctx.strokeRect(bx, by, size, size);
    }
  };
  useEffect(() => {
    draw.current();
  }, [opts, large]);
  useEffect(() => {
    const ro = new ResizeObserver(() => draw.current());
    if (canvas.current) ro.observe(canvas.current);
    return () => ro.disconnect();
  }, []);
  useEffect(() => {
    let ended = false,
      timer = 0,
      previous = "",
      changed = 0,
      last = 0,
      fps = 0;

    let connection: AbortController | null = null;
    const visibility = () => {
      if (document.hidden) connection?.abort();
    };
    document.addEventListener("visibilitychange", visibility);
    const display = async (blob: Blob, key: string) => {
      const [im, tag] = await Promise.all([
        createImageBitmap(blob),
        blob.slice(0, 118).arrayBuffer(),
      ]);
      const frame = previewTimecode(new Uint8Array(tag));
      key = frame.key || key;
      if (ended || document.hidden) {
        im.close();
        return;
      }
      const now = performance.now();
      if (previous !== key) {
        if (last && now > last)
          fps = fps
            ? fps * 0.72 + (0.28 * 1000) / (now - last)
            : 1000 / (now - last);
        last = changed = now;
        previous = key;
      }
      const stale = now - changed > 2700;
      image.current?.close();
      image.current = im;
      draw.current();
      setCode(frame);
      setBad(stale);
      setInfo(
        (stale ? "画面未更新" : fps ? fps.toFixed(1) + " fps" : "已收到画面") +
          " · " +
          im.width +
          " × " +
          im.height,
      );
    };
    const next = async () => {
      if (ended) return;
      if (document.hidden) {
        setBad(true);
        setInfo("页面隐藏，已暂停");
        timer = window.setTimeout(next, 350);
        return;
      }
      let delay = large ? 8 : 90;
      const live = stream && !full;
      const ac = new AbortController();
      connection = ac;
      try {
        const r = await fetch(
          "/api/v2/cv610/" +
            (live ? "live/" : "preview/") +
            encodeURIComponent(id) +
            (live ? "" : "?fresh=true&full=" + full),
          { cache: "no-store", signal: ac.signal },
        );
        if (!r.ok) throw Error((await r.json()).detail || "暂时无画面");
        if (!live) {
          await display(
            await r.blob(),
            r.headers.get("X-Frame-Digest") || String(performance.now()),
          );
        } else {
          const reader = r.body!.getReader();
          let buffer = new Uint8Array(0);
          while (!ended && !document.hidden) {
            const { value, done } = await reader.read();
            if (done) throw Error("正在切换画面");
            const joined = new Uint8Array(buffer.length + value.length);
            joined.set(buffer);
            joined.set(value, buffer.length);
            buffer = joined;
            let latest: Blob | null = null;
            while (buffer.length >= 4) {
              const n = new DataView(
                buffer.buffer,
                buffer.byteOffset,
                4,
              ).getUint32(0);
              if (n < 4 || n > 2097152) throw Error("预览帧长度异常");
              if (buffer.length < 4 + n) break;
              latest = new Blob([buffer.slice(4, 4 + n)], {
                type: "image/jpeg",
              });
              buffer = buffer.subarray(4 + n);
            }
            if (latest) await display(latest, String(performance.now()));
          }
        }
      } catch (e) {
        if (!ended) {
          setBad(true);
          setInfo(
            "等待 · " + String(e instanceof Error ? e.message : e).slice(0, 90),
          );
          delay = 350;
          last = fps = 0;
        }
      } finally {
        ac.abort();
      }
      if (!ended) timer = window.setTimeout(next, delay);
    };
    setCode(null);
    setInfo("正在等待新帧");
    setBad(true);
    next();
    return () => {
      ended = true;
      document.removeEventListener("visibilitychange", visibility);
      connection?.abort();
      window.clearTimeout(timer);
      image.current?.close();
      image.current = null;
    };
  }, [id, full, large, active, stream]);
  const point = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const c = e.currentTarget,
      b = c.getBoundingClientRect();
    return {
      x: ((e.clientX - b.left) * c.width) / b.width,
      y: ((e.clientY - b.top) * c.height) / b.height,
    };
  };
  const clamp = (x: number) => Math.min(1, Math.max(0, x));
  return (
    <div
      ref={host}
      className={
        "cv-monitor-tile " + (large ? "large " : "") + (bad ? "stale" : "")
      }
    >
      <div className="cv-monitor-line">
        <strong>{name}</strong>
        <span aria-live="off">{info}</span>
      </div>
      <div className="cv-monitor-picture">
        <canvas
          ref={canvas}
          aria-label={name + " 实时画面"}
          onClick={() => {
            if (!large) open();
          }}
          onPointerDown={(e) => {
            if (!large) return;
            e.currentTarget.setPointerCapture(e.pointerId);
            drag.current = { ...point(e), origin: { ...center.current } };
          }}
          onPointerMove={(e) => {
            const a = drag.current;
            if (!a || !large || !opts.zoom) return;
            const b = point(e),
              t = transform.current;
            center.current = {
              x: clamp(a.origin.x - (b.x - a.x) / t.w),
              y: clamp(a.origin.y - (b.y - a.y) / t.h),
            };
            draw.current();
          }}
          onPointerCancel={() => (drag.current = null)}
          onPointerUp={(e) => {
            const a = drag.current;
            if (!a || !large) return;
            drag.current = null;
            const b = point(e),
              t = transform.current;
            if (Math.hypot(b.x - a.x, b.y - a.y) < 8 || !opts.zoom) {
              center.current = {
                x: clamp((b.x - t.x) / t.w),
                y: clamp((b.y - t.y) / t.h),
              };
              draw.current();
            }
          }}
        />
        <span
          className={"cv-frame-tc" + (bad || code?.warn ? " warn" : "")}
          title={bad ? info : code?.detail}
          aria-live="off"
        >
          {bad ? "时间码暂停" : code?.label || "等待时间码"}
        </span>
      </div>
      {large && !bad && code?.key && (
        <div className="cv-tc-detail">{code.detail}</div>
      )}
      {large ? (
        <div className="cv-monitor-line">
          <span>
            框内清晰度 <b>{bad ? "—" : score.toFixed(2)}</b>
          </span>
          <button
            className="btn"
            onClick={() => {
              center.current = { x: 0.5, y: 0.5 };
              draw.current();
            }}
          >
            回到中心
          </button>
        </div>
      ) : (
        <button className="btn" onClick={open}>
          放大对焦
        </button>
      )}
    </div>
  );
}
export default function CV610Monitor({
  ids,
  names,
  active,
  close,
  stream,
}: Props) {
  const ref = useRef<HTMLElement>(null);
  const [one, pick] = useState(ids.length === 1 ? ids[0] : ""),
    [wide, W] = useState(false);
  const [opts, O] = useState<Options>({
    zoom: 0,
    grid: true,
    hist: false,
    zebra: false,
    edges: false,
    full: false,
    reticle: true,
  });
  useEffect(() => {
    const f = () => W(document.fullscreenElement === ref.current);
    document.addEventListener("fullscreenchange", f);
    return () => document.removeEventListener("fullscreenchange", f);
  }, []);
  useEffect(() => {
    ref.current?.scrollIntoView({ block: "nearest" });
  }, []);
  const locked = active.includes(one);
  return (
    <section className="panel cv-preview cv-monitor" ref={ref}>
      <div className="cv-bar">
        <h2>实时监看</h2>
        {one && ids.length > 1 && (
          <button className="btn" onClick={() => pick("")}>
            返回多画面
          </button>
        )}
        <button
          className="btn"
          onClick={() =>
            wide ? document.exitFullscreen() : ref.current?.requestFullscreen()
          }
        >
          {wide ? <Minimize size={15} /> : <Maximize size={15} />}
          {wide ? "退出全屏" : "全屏"}
        </button>
        <button className="btn" onClick={close}>
          关闭预览
        </button>
      </div>
      {one && (
        <>
          <div className="cv-bar">
            {ids.length > 1 && (
              <select
                value={one}
                aria-label="监看机位"
                onChange={(e) => pick(e.target.value)}
              >
                {ids.map((id) => (
                  <option key={id} value={id}>
                    {names[id] || id}
                  </option>
                ))}
              </select>
            )}
            <button
              className={"btn " + (opts.full && !locked ? "primary" : "")}
              disabled={locked}
              aria-pressed={opts.full && !locked}
              onClick={() => O({ ...opts, full: !opts.full })}
            >
              4K 精调
            </button>
            {[0, 1, 2, 4].map((z) => (
              <button
                className={"btn " + (opts.zoom === z ? "primary" : "")}
                key={z}
                onClick={() => O({ ...opts, zoom: z })}
              >
                {z ? z + "∶1" : "适应窗口"}
              </button>
            ))}
            <button
              className="btn"
              aria-pressed={opts.grid}
              onClick={() => O({ ...opts, grid: !opts.grid })}
            >
              <Grid3X3 size={15} />
              九宫格
            </button>
            <button
              className="btn"
              aria-pressed={opts.hist}
              onClick={() => O({ ...opts, hist: !opts.hist })}
            >
              RGB 直方图
            </button>
            <button
              className="btn"
              aria-pressed={opts.zebra}
              onClick={() => O({ ...opts, zebra: !opts.zebra })}
            >
              明暗斑马纹
            </button>
            <button
              className="btn"
              aria-pressed={opts.edges}
              onClick={() => O({ ...opts, edges: !opts.edges })}
            >
              <ScanLine size={15} />
              框内峰值对焦
            </button>
          </div>
          <p>
            {locked
              ? "采集中使用副码流，结束后可恢复 4K 精调。"
              : opts.full
                ? "4K 原图刷新较慢，适合静态对焦。"
                : "使用副码流取景。"}
            黄色标出任一通道 ≥250，蓝色标出全部通道
            ≤5。中心和四角按左上、右上、左下、右下显示预览细节分数。点击目标选取对焦区域，放大后拖动画面。手动转动镜头时，在相同构图、倍率和光线下比较读数，越高通常越清晰。噪声也会影响读数。
          </p>
        </>
      )}
      <div className={"cv-monitor-grid " + (one ? "solo" : "")}>
        {(one ? [one] : ids).map((id) => (
          <Tile
            key={id}
            id={id}
            name={names[id] || id}
            active={active.includes(id)}
            stream={stream && (!!one || ids.length <= 4)}
            large={!!one}
            opts={opts}
            open={() => pick(id)}
          />
        ))}
      </div>
    </section>
  );
}
