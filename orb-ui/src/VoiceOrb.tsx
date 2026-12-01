// VoiceOrb — the Phantom assistant's face. A dotted shell that gathers
// inward while it listens, circulates while it thinks and radiates
// outward while it speaks, blending between behaviours instead of cutting.
//
// Web/canvas port of `<VoiceOrb>` from expo-thinking-orbs (MIT), itself a
// port of thinking-orbs by Jakub Antalik (MIT). Engine files in this
// folder keep their upstream headers; see ./LICENSE-THIRD-PARTY.md.

import { useEffect, useMemo, useRef, type CSSProperties, type RefObject } from 'react';
import { scaleCounts, scaleRadii, VOICE_PROFILE, type ModeOpts } from './profiles';
import { acquireDotBuffer, acquireDynamics } from './scratch';
import {
  buildVoice,
  precomputeVoice,
  VOICE_BUFFERING,
  VOICE_CONNECTING,
  VOICE_DISCONNECTED,
  VOICE_IDLE,
  VOICE_INITIALIZING,
  VOICE_LISTENING,
  VOICE_SPEAKING,
  VOICE_THINKING,
  type VoiceBehaviour,
} from './voice';
import { applyVoicePass } from './voice-pass';
import { buildRamp, paintDots, parseColor, type RGB } from './paint';

export type VoiceOrbState =
  | 'disconnected'
  | 'connecting'
  | 'pre-connect-buffering'
  | 'failed'
  | 'initializing'
  | 'idle'
  | 'listening'
  | 'thinking'
  | 'speaking';

export interface OrbBands {
  low: number;
  mid: number;
  high: number;
}

type Live<T> = T | RefObject<T>;

export interface VoiceOrbProps {
  state?: VoiceOrbState;
  /** Mic level 0–1. Used while `listening`. Number, or a ref written at frame rate. */
  inputLevel?: Live<number>;
  /** Assistant audio level 0–1. Used while `speaking`. */
  outputLevel?: Live<number>;
  /** Optional band split (low/mid/high) for word-level ripple, same direction rules. */
  inputBands?: RefObject<OrbBands>;
  outputBands?: RefObject<OrbBands>;
  size?: number;
  /** Ink colour (hex). */
  color?: string;
  /** Optional second colour; the cloud drifts between the two. */
  colorTo?: string;
  /** Colour the far/dim dots fade into (match the background). Default black. */
  fadeTo?: string;
  /** Draw for a see-through background: the far side fades to transparent. */
  transparent?: boolean;
  paused?: boolean;
  className?: string;
  style?: CSSProperties;
  label?: string;
}

const BEHAVIOUR: Record<VoiceOrbState, VoiceBehaviour> = {
  'disconnected': VOICE_DISCONNECTED,
  'connecting': VOICE_CONNECTING,
  'pre-connect-buffering': VOICE_BUFFERING,
  'failed': VOICE_DISCONNECTED,
  'initializing': VOICE_INITIALIZING,
  'idle': VOICE_IDLE,
  'listening': VOICE_LISTENING,
  'thinking': VOICE_THINKING,
  'speaking': VOICE_SPEAKING,
};

const LABELS: Record<VoiceOrbState, string> = {
  'disconnected': 'Disconnected',
  'connecting': 'Connecting…',
  'pre-connect-buffering': 'Buffering…',
  'failed': 'Connection failed',
  'initializing': 'Starting…',
  'idle': 'Ready',
  'listening': 'Listening…',
  'thinking': 'Thinking…',
  'speaking': 'Speaking…',
};

const ATTACK_MS = 45;
const RELEASE_MS = 240;
const BLEND_MS = 280;
const MAX_DT_MS = 100;
const REDUCED_SPEED = 0.3;
const REDUCED_AMP = 0.85;
const REDUCED_BANDS = 0.3;
const COLOR_CYCLE_MS = 9000;
const COLOR_SPREAD = 0.5;

function read<T extends number>(v: Live<T> | undefined): number {
  if (v == null) return 0;
  const n = typeof v === 'number' ? v : ((v as RefObject<T>).current ?? 0);
  return n > 0 ? (n > 1 ? 1 : n) : 0;
}

function filter(cur: number, target: number, dt: number): number {
  const tau = target > cur ? ATTACK_MS : RELEASE_MS;
  const next = cur + (target - cur) * (1 - Math.exp(-dt / tau));
  return target === 0 && next < 1e-4 ? 0 : next;
}

const easeInOut = (x: number) => (x < 0.5 ? 2 * x * x : 1 - Math.pow(-2 * x + 2, 2) / 2);

function resolveShell(size: number): { opts: ModeOpts; speed: number } {
  // Two tuned designs, as upstream: small (chip) and large.
  const small = size < 36;
  let opts: ModeOpts = { ...VOICE_PROFILE };
  const count = small ? 0.14 : 0.58;
  const radius = small ? 1.7 : 1.05;
  opts = scaleCounts(opts, count);
  opts = scaleRadii(opts, radius);
  return { opts, speed: small ? 0.95 : 1.0 };
}

export function VoiceOrb({
  state = 'idle',
  inputLevel,
  outputLevel,
  inputBands,
  outputBands,
  size = 140,
  color = '#e8f0ff',
  colorTo,
  fadeTo = '#000000',
  transparent = false,
  paused = false,
  className,
  style,
  label,
}: VoiceOrbProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  // Latest props, read inside the rAF loop without re-subscribing.
  const live = useRef({ state, inputLevel, outputLevel, inputBands, outputBands, paused });
  live.current = { state, inputLevel, outputLevel, inputBands, outputBands, paused };

  const shell = useMemo(() => {
    const { opts, speed } = resolveShell(size);
    return { opts, speed, data: precomputeVoice(opts) };
  }, [size]);

  const fade = useMemo(() => parseColor(fadeTo, [0, 0, 0] as RGB), [fadeTo]);
  const inkA = useMemo(() => parseColor(color, [0.9, 0.94, 1] as RGB), [color]);
  const rampA = useMemo(() => buildRamp(inkA, transparent ? inkA : fade), [inkA, fade, transparent]);
  const rampB = useMemo(
    () => {
      if (!colorTo) return null;
      const ink = parseColor(colorTo, [0.5, 0.7, 1] as RGB);
      return buildRamp(ink, transparent ? ink : fade);
    },
    [colorTo, fade, transparent],
  );

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(size * dpr);
    canvas.height = Math.round(size * dpr);

    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    let reduced = mq.matches;
    const onMq = () => (reduced = mq.matches);
    mq.addEventListener('change', onMq);

    // Animation state.
    let phase = 0;
    let level = 0;
    let bLow = 0, bMid = 0, bHigh = 0;
    let from = BEHAVIOUR[live.current.state];
    let to = from;
    let mix = 1;
    let mixStart = 0;
    let lastState = live.current.state;
    let last = 0;
    let raf = 0;
    let running = true;
    let drawn = false;
    const rMin = shell.opts.rMin ?? 0.3;

    const frame = (now: number) => {
      if (!running) return;
      raf = requestAnimationFrame(frame);
      const L = live.current;

      // State change → start a blend.
      if (L.state !== lastState) {
        const next = BEHAVIOUR[L.state];
        lastState = L.state;
        if (next !== to) {
          if (mix >= 0.5) from = to;
          to = next;
          mix = 0;
          mixStart = now;
        }
      }
      if (mix < 1) mix = Math.min(1, easeInOut(Math.min(1, (now - mixStart) / BLEND_MS)));

      let dt = last === 0 ? 16 : now - last;
      last = now;
      if (dt > MAX_DT_MS) dt = MAX_DT_MS;

      const frozen = L.state === 'failed' || L.paused;
      if (frozen && drawn) return; // hold the last drawn frame (but always paint one)

      phase += (dt / 1000) * shell.speed * (reduced ? REDUCED_SPEED : 1);

      // Only one direction is ever the thing being heard.
      const listening = L.state === 'listening';
      const speaking = L.state === 'speaking';
      const ampSrc = listening ? read(L.inputLevel) : speaking ? read(L.outputLevel) : 0;
      level = filter(level, ampSrc, dt);
      const bands = listening ? L.inputBands?.current : speaking ? L.outputBands?.current : undefined;
      bLow = filter(bLow, bands ? Math.min(1, Math.max(0, bands.low)) : 0, dt);
      bMid = filter(bMid, bands ? Math.min(1, Math.max(0, bands.mid)) : 0, dt);
      bHigh = filter(bHigh, bands ? Math.min(1, Math.max(0, bands.high)) : 0, dt);

      const buf = acquireDotBuffer(shell.data.dotCount);
      const dyn = acquireDynamics(reduced ? REDUCED_AMP : level, from, to, mix);
      buildVoice(buf, size, phase, shell.opts, shell.data, dyn);
      if (bLow > 0 || bMid > 0 || bHigh > 0) {
        if (reduced) applyVoicePass(buf, size, phase, REDUCED_BANDS, REDUCED_BANDS, REDUCED_BANDS);
        else applyVoicePass(buf, size, phase, bLow, bMid, bHigh);
      }

      const shift = rampB
        ? reduced ? 0.5 : 0.5 + 0.5 * Math.sin((now / COLOR_CYCLE_MS) * Math.PI * 2)
        : 0;

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, size, size);
      paintDots(ctx, buf, rampA, rampB, shift, COLOR_SPREAD, rMin, transparent ? 0.9 : 0);
      drawn = true;
    };

    // Don't burn CPU/GPU when the window is hidden.
    const onVis = () => {
      if (document.hidden) {
        cancelAnimationFrame(raf);
        last = 0;
      } else if (running) {
        // One chain only: a window that comes back may or may not have kept its old one.
        cancelAnimationFrame(raf);
        raf = requestAnimationFrame(frame);
      }
    };
    document.addEventListener('visibilitychange', onVis);
    raf = requestAnimationFrame(frame);

    return () => {
      running = false;
      cancelAnimationFrame(raf);
      document.removeEventListener('visibilitychange', onVis);
      mq.removeEventListener('change', onMq);
    };
  }, [size, shell, rampA, rampB, transparent]);

  return (
    <canvas
      ref={canvasRef}
      role="img"
      aria-label={label ?? LABELS[state]}
      className={className}
      style={{ width: size, height: size, display: 'block', ...style }}
    />
  );
}

export default VoiceOrb;
