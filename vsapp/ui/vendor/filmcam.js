// The guest page's camera maths, a direct port of the phone app's CropMath.kt / CropAnimator / ZoomPolicy.kt so a guest zooms
// exactly like a phone does (same window, same ease, same lens steps). Pure functions: no DOM, tested under node.
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory(); else root.FilmCam = factory();
})(this, function () {
  const MAX_SCALE = 4, PRESETS = [0.5, 1, 2, 3], STEP_SLACK = 0.1;
  const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, Number.isFinite(x) ? x : lo));

  // The window for a zoom of `scale` centred on (cx, cy), slid back inside the frame so there are never black bars.
  function cropWindow(cx, cy, scale) {
    const s = 1 / clamp(scale, 1, MAX_SCALE), half = s / 2;
    return {left: clamp(clamp(cx, 0, 1) - half, 0, 1 - s), top: clamp(clamp(cy, 0, 1) - half, 0, 1 - s), size: s};
  }
  const ease = p => { const x = clamp(p, 0, 1); return 1 - (1 - x) * (1 - x); };       // ease-out: moves at once, settles gently (the stream is ~2 s behind, a slow start read as late then sudden)

  // Eases the crop from wherever it is now to a new target over rampMs; the scale moves evenly in log space.
  class Animator {
    constructor() { this.from = [0.5, 0.5, 1]; this.to = [0.5, 0.5, 1]; this.start = 0; this.ramp = 0; }
    set(cx, cy, scale, rampMs, nowMs) {
      this.from = this.stateAt(nowMs);
      this.to = [clamp(cx, 0, 1), clamp(cy, 0, 1), clamp(scale, 1, MAX_SCALE)];
      // at the whole frame the centre does not show, but easing it from the last zoom's spot made a second zoom lean there first
      if (this.from[2] <= 1.0001) this.from = [this.to[0], this.to[1], this.from[2]];
      this.start = nowMs; this.ramp = Math.max(0, Number.isFinite(rampMs) ? rampMs : 0);
    }
    stateAt(nowMs) {
      const p = this.ramp <= 0 ? 1 : (nowMs - this.start) / this.ramp, e = ease(p), [fx, fy, fs] = this.from, [tx, ty, ts] = this.to;
      const s = Math.exp(Math.log(fs) + (Math.log(ts) - Math.log(fs)) * e);
      return [fx + (tx - fx) * e, fy + (ty - fy) * e, e >= 1 ? ts : s];
    }
    scaleAt(nowMs) { return this.stateAt(nowMs)[2]; }
    // extraScale: a digital lens step (2 = the 2x button on a phone with no real zoom) multiplying the crop. The phone's lens is hardware
    // and never has a crop centre, so here the centre eases back to the middle as the hold-to-zoom lets go (the server keeps its last spot).
    windowAt(nowMs, extraScale) {
      const [x, y, s] = this.stateAt(nowMs), extra = extraScale || 1;
      if (extra <= 1) return cropWindow(x, y, s);
      const w = Math.min(1, 2 * (1 - 1 / s));
      return cropWindow(0.5 + (x - 0.5) * w, 0.5 + (y - 0.5) * w, s * extra);
    }
    settled(nowMs) { return this.ramp <= 0 || nowMs - this.start >= this.ramp; }
    // true while the picture is (or is still easing) away from the whole frame
    active(nowMs, extraScale) { return !(this.settled(nowMs) && this.to[2] * (extraScale || 1) <= 1.0001); }
  }

  // The lens steps shown: cameras stop just short of a step (the Pixel ultrawide is 0.53), so a step that close is shown.
  const availablePresets = (min, max) => PRESETS.filter(z => z >= min - STEP_SLACK && z <= max + STEP_SLACK);
  // The step to light for the camera's actual ratio (a browser may report 1.998 for 2), or null between steps.
  const litPreset = actual => Number.isFinite(actual) ? (PRESETS.find(z => Math.abs(z - actual) < 0.05) || null) : null;    // not the nullish operator: Safari 12 (iOS 12) cannot parse it

  // Angle between the gravity vector when the phone was set up and now (degrees), or null if a reading is unusable (UplinkProtocol.kt).
  function tiltDegrees(ref, cur) {
    if (!ref || !cur) return null;
    const ok = v => v.length === 3 && v.every(x => typeof x === "number" && Number.isFinite(x));
    if (!ok(ref) || !ok(cur)) return null;
    const a = Math.hypot(...ref), b = Math.hypot(...cur);
    if (a < 1 || b < 1) return null;
    const cos = clamp((ref[0] * cur[0] + ref[1] * cur[1] + ref[2] * cur[2]) / (a * b), -1, 1);
    return Math.acos(cos) * 180 / Math.PI;
  }

  // The report's battery fields from a browser BatteryManager (Chromium only). minutes_left is the browser's own discharge estimate,
  // only while on battery and only when it has one; nothing is invented.
  function batteryFields(b) {
    if (!b || typeof b.level !== "number" || !Number.isFinite(b.level)) return {};
    const out = {battery_pct: Math.round(clamp(b.level, 0, 1) * 100), charging: !!b.charging};
    if (!b.charging && Number.isFinite(b.dischargingTime) && b.dischargingTime > 0) out.minutes_left = Math.round(b.dischargingTime / 60);
    return out;
  }

  return {MAX_SCALE, tiltDegrees, batteryFields, PRESETS, STEP_SLACK, cropWindow, ease, Animator, availablePresets, litPreset};
});
