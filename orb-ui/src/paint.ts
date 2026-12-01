// Canvas 2D painter for the dot cloud.
//
// Derived from thinking-orbs / expo-thinking-orbs (MIT, © Jakub Antalik) —
// engine/paint.ts. The original records a Skia picture; here the same
// far→near counting sort feeds plain canvas arcs. Colours come from a
// precomputed ink ramp so no colour string is built per dot.

import type { DotBuffer } from './scratch';

/** Depth buckets for the z-sort (linear counting sort, no comparator). */
const Z_BUCKETS = 1024;

export type RGB = [number, number, number];

/** 256-step ink ramp: index 0 = full ink, 255 = fades into `extreme`. */
export type InkRamp = RGB[];

export function buildRamp(ink: RGB, extreme: RGB = [0, 0, 0]): InkRamp {
  const out: InkRamp = new Array(256);
  for (let i = 0; i < 256; i++) {
    const f = i / 255;
    out[i] = [
      ink[0] + (extreme[0] - ink[0]) * f,
      ink[1] + (extreme[1] - ink[1]) * f,
      ink[2] + (extreme[2] - ink[2]) * f,
    ];
  }
  return out;
}

export function parseColor(css: string, fallback: RGB): RGB {
  const m = /^#?([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(css.trim());
  if (!m) return fallback;
  let h = m[1]!;
  if (h.length === 3) h = h.split('').map((c) => c + c).join('');
  const n = parseInt(h, 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}

let order = new Int32Array(0);
let bucket = new Int32Array(0);
const counts = new Int32Array(Z_BUCKETS);

/**
 * Sort the buffered dots far→near and draw them. `shift`/`spread` blend
 * between two ramps (see the original: shift moves the whole cloud,
 * spread adds the dot's own ink level so near/far dots differ in hue).
 */
export function paintDots(
  ctx: CanvasRenderingContext2D,
  buf: DotBuffer,
  rampA: InkRamp,
  rampB: InkRamp | null,
  shift: number,
  spread: number,
  rMin: number,
  fadeAlpha = 0,
): void {
  const n = buf.count;
  const zs = buf.zs;
  if (order.length < n) {
    order = new Int32Array(n);
    bucket = new Int32Array(n);
  }
  counts.fill(0);

  let zMin = Infinity;
  let zMax = -Infinity;
  for (let i = 0; i < n; i++) {
    const z = zs[i]!;
    if (z < zMin) zMin = z;
    if (z > zMax) zMax = z;
  }
  const span = zMax - zMin;
  const scale = span > 0 ? (Z_BUCKETS - 1) / span : 0;
  for (let i = 0; i < n; i++) {
    const b = ((zs[i]! - zMin) * scale) | 0;
    bucket[i] = b;
    counts[b]!++;
  }
  let running = 0;
  for (let b = 0; b < Z_BUCKETS; b++) {
    const c = counts[b]!;
    counts[b] = running;
    running += c;
  }
  for (let i = 0; i < n; i++) order[counts[bucket[i]!]!++] = i;

  const { xs, ys, rs, ws, as } = buf;
  const TAU = Math.PI * 2;
  let lastAlpha = -1;
  for (let i = 0; i < n; i++) {
    const d = order[i]!;
    const alpha = as[d]!;
    if (alpha < 0.02) continue;
    let w = ws[d]!;
    w = w < 0 ? 0 : w > 1 ? 1 : w;
    const idx = Math.round(w * 255);
    const a = rampA[idx]!;
    let r = a[0], g = a[1], b = a[2];
    if (rampB) {
      let m = shift + spread * (w - 0.5);
      m = m < 0 ? 0 : m > 1 ? 1 : m;
      const c = rampB[idx]!;
      r += (c[0] - r) * m;
      g += (c[1] - g) * m;
      b += (c[2] - b) * m;
    }
    // On a see-through background the far side must fade away, not turn into dark dots.
    const shown = fadeAlpha > 0 ? alpha * Math.max(0.04, 1 - fadeAlpha * w) : alpha;
    if (shown !== lastAlpha) {
      ctx.globalAlpha = shown;
      lastAlpha = shown;
    }
    ctx.fillStyle = `rgb(${(r * 255) | 0},${(g * 255) | 0},${(b * 255) | 0})`;
    const rad = rs[d]!;
    ctx.beginPath();
    ctx.arc(xs[d]!, ys[d]!, rad < rMin ? rMin : rad, 0, TAU);
    ctx.fill();
  }
  ctx.globalAlpha = 1;
}
