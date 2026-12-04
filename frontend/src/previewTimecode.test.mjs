import test from "node:test";
import assert from "node:assert/strict";
import { previewTimecode as parse } from "./previewTimecode.ts";
const jpeg = (s) =>
  Uint8Array.from([
    255,
    216,
    255,
    239,
    0,
    s.length + 2,
    ...Buffer.from(s),
    255,
    217,
  ]);
test("UTC rounds to the frame and wraps midnight", () => {
  assert.match(
    parse(jpeg("ACTC1 86399999000 25 -1 0 900")).label,
    /00:00:00:00/,
  );
  assert.match(parse(jpeg("ACTC1 500000 60 -1 0 901")).label, /00:00:00:30/);
});
test("MOV index overrides the UTC grid while the measured timestamp is retained", () => {
  const f = parse(jpeg("ACTC1 1000123 40 39 2300 990"));
  assert.match(f.label, /MOV UTC 00:00:00:39/);
  assert.match(f.detail, /01.000123/);
  assert.ok(f.warn);
  assert.equal(f.key, "990");
});
test("no wall time substitution for unsynced, legacy or truncated previews", () => {
  assert.match(parse(jpeg("ACTC1 0 25 -1 0 999")).label, /对时/);
  for (const v of [
    Uint8Array.of(255, 216, 255, 224),
    jpeg("ACTC1 1 0 -1 0 999"),
    jpeg("ACTC1 123 25 -1 0 999").slice(0, 12),
  ])
    assert.match(parse(v).label, /无采集/);
});
