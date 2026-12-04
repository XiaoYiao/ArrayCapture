// JPEG APP15 emitted by ArrayCapture. No wall-clock extrapolation between frames.
export function previewTimecode(bytes: Uint8Array) {
  const unavailable = {
    label: "无采集时间码",
    detail: "此帧未携带时间码，请核对机位固件",
    key: "",
    warn: true,
  };
  if (
    bytes[0] !== 255 ||
    bytes[1] !== 216 ||
    bytes[2] !== 255 ||
    bytes[3] !== 239
  )
    return unavailable;
  const end = 4 + bytes[4] * 256 + bytes[5];
  if (end < 15 || end > bytes.length || end > 118) return unavailable;
  const text = new TextDecoder().decode(bytes.subarray(6, end));
  const match = /^ACTC1 (\d+) (\d+) (-1|\d+) (\d+) (\d+)$/.exec(text);
  if (!match) return unavailable;
  const [us, fps, movie, hold, pts] = match.slice(1).map(Number);
  if (
    ![us, fps, movie, hold, pts].every(Number.isSafeInteger) ||
    fps < 1 ||
    fps > 120 ||
    !pts ||
    (movie >= 0 && !Number.isSafeInteger(Math.floor(movie / fps) * 1000))
  )
    return unavailable;
  const key = String(pts);
  if (!us)
    return {
      label: "等待电脑对时",
      detail: "暂无可靠的采集时刻",
      key,
      warn: true,
    };
  const sec = Math.floor(us / 1e6);
  const index =
    movie >= 0
      ? movie
      : sec * fps + Math.floor(((us % 1e6) * fps + 500000) / 1e6);
  const display = new Date(Math.floor(index / fps) * 1000);
  if (!Number.isFinite(display.valueOf())) return unavailable;
  const tc =
    display.toISOString().slice(11, 19) +
    ":" +
    String(index % fps).padStart(2, "0");
  const actual =
    new Date(Math.floor(us / 1000))
      .toISOString()
      .slice(0, 19)
      .replace("T", " ") +
    "." +
    String(us % 1e6).padStart(6, "0");
  return {
    label:
      (movie >= 0 ? "MOV" : "采集") +
      " UTC " +
      tc +
      " · " +
      fps +
      " fps" +
      (hold ? " · 对时延用" : ""),
    detail:
      "采集时刻 " +
      actual +
      " UTC" +
      (movie >= 0 ? " · 已匹配录像帧" : " · 按采集帧率换算") +
      (hold ? " · 对时样本已用 " + hold + " ms" : ""),
    key,
    warn: hold > 0,
  };
}
