// Work on a small copy of the original frame. No changes to recorded pixels.
export function scopes(
  ctx: CanvasRenderingContext2D,
  im: CanvasImageSource,
  x: number,
  y: number,
  w: number,
  h: number,
  d: number,
  zebra: boolean,
  hist: boolean,
) {
  const c = document.createElement("canvas");
  c.width = 320;
  c.height = 180;
  const g = c.getContext("2d", { willReadFrequently: true })!;
  g.drawImage(im, 0, 0, 320, 180);
  const raw = g.getImageData(0, 0, 320, 180).data,
    mask = g.createImageData(320, 180);
  const bins = Array.from({ length: 3 }, () => new Uint32Array(64)),
    sharp = [0, 0, 0, 0, 0],
    centers = [
      [160, 90],
      [45, 32],
      [275, 32],
      [45, 148],
      [275, 148],
    ];
  let hi = 0,
    lo = 0;
  for (let j = 0; j < 180; j++)
    for (let i = 0; i < 320; i++) {
      const k = 4 * (j * 320 + i),
        r = raw[k],
        v = raw[k + 1],
        b = raw[k + 2];
      for (let ch = 0; ch < 3; ch++) bins[ch][raw[k + ch] >> 2]++;
      const hot = Math.max(r, v, b) >= 250,
        dark = Math.max(r, v, b) <= 5;
      if (hot) hi++;
      if (dark) lo++;
      if (zebra && (hot || dark) && (i + j) % 8 < 4) {
        mask.data[k] = hot ? 255 : 40;
        mask.data[k + 1] = hot ? 180 : 145;
        mask.data[k + 2] = dark ? 255 : 10;
        mask.data[k + 3] = 205;
      }
    }
  centers.forEach(([cx, cy], i) => {
    let sum = 0;
    for (let j = cy - 12; j < cy + 12; j++)
      for (let a = cx - 12; a < cx + 12; a++) {
        const k = (320 * j + a) * 4 + 1;
        sum += Math.abs(raw[k] - raw[k - 4]) + Math.abs(raw[k] - raw[k - 1280]);
      }
    sharp[i] = Math.round(sum / 576);
  });
  ctx.save();
  if (zebra) {
    g.putImageData(mask, 0, 0);
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(c, x, y, w, h);
  }
  if (hist) {
    const sw = Math.min(236 * d, ctx.canvas.width * 0.55),
      sx = ctx.canvas.width - sw - 10 * d,
      sy = 10 * d,
      sh = 106 * d;
    ctx.fillStyle = "rgba(6,14,14,.82)";
    ctx.fillRect(sx, sy, sw, sh);
    const peak = Math.sqrt(Math.max(1, ...bins.flatMap((a) => Array.from(a))));
    bins.forEach((a, n) => {
      ctx.strokeStyle = ["#ff8580", "#96f299", "#80bfff"][n];
      ctx.lineWidth = 1.4 * d;
      ctx.beginPath();
      a.forEach((v, i) =>
        ctx.lineTo(
          sx + 6 * d + (i * (sw - 12 * d)) / 63,
          sy + 60 * d - (54 * d * Math.sqrt(v)) / peak,
        ),
      );
      ctx.stroke();
    });
    ctx.fillStyle = "white";
    ctx.font = Math.min(12 * d, sw / 17) + "px sans-serif";
    ctx.fillText(
      "亮 " + (hi / 576).toFixed(1) + "%   暗 " + (lo / 576).toFixed(1) + "%",
      sx + 6 * d,
      sy + 78 * d,
    );
    ctx.fillText(
      "中心 / 四角  " + sharp.join("  "),
      sx + 6 * d,
      sy + 96 * d,
      sw - 12 * d,
    );
  }
  ctx.restore();
}
