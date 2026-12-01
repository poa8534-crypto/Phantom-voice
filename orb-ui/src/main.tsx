// The orb window's page: the same orb as Phantom's floating overlay. The Python app calls window.phantomOrb.set(...).
import { createRoot } from 'react-dom/client';
import { useEffect, useRef, useState } from 'react';
import { VoiceOrb, type VoiceOrbState } from './VoiceOrb';
import { TINT, type Mood } from './mood';

interface Msg { state: VoiceOrbState; mood?: Mood; visible?: boolean; caption?: string; sources?: string[] }

function App() {
  const [m, setM] = useState<Msg>({ state: 'listening', visible: false });
  const [shown, setShown] = useState(false);
  const level = useRef(0);
  useEffect(() => {
    (window as any).phantomOrb = {
      set: (next: Msg) => {
        setM(next);
        const visible = next.visible !== false;
        if (visible) document.dispatchEvent(new Event('visibilitychange'));
        setTimeout(() => setShown(visible), visible ? 60 : 0);
      },
      level: (v: number) => { level.current = v; },
    };
  }, []);
  const tint = TINT[m.mood ?? 'calm'];
  return (
    <div style={{ height: '100vh', width: '100vw', display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'flex-end' }}>
      <div style={{
        opacity: shown ? 1 : 0, transform: shown ? 'translateY(0) scale(1)' : 'translateY(70px) scale(0.82)',
        transition: shown ? 'opacity 420ms ease-out, transform 640ms cubic-bezier(0.2, 0.9, 0.25, 1.12)' : 'opacity 300ms ease-in, transform 360ms ease-in',
        display: 'flex', flexDirection: 'column', alignItems: 'center',
      }}>
        <VoiceOrb state={m.state} size={260} inputLevel={level} outputLevel={level} color={tint[0]} colorTo={tint[1]} transparent />
        {m.caption ? <div style={{ maxWidth: 300, textAlign: 'center', color: '#e2e8f0', fontSize: 13, textShadow: '0 1px 6px #000', marginTop: -18 }}>{m.caption}</div> : null}
        {m.sources?.length ? <div style={{ maxWidth: 300, textAlign: 'center', color: '#94a3b8', fontSize: 10, marginTop: 4, wordBreak: 'break-all' }}>{m.sources.slice(0, 3).join('\n')}</div> : null}
      </div>
    </div>
  );
}
// Preview for screenshots: orb_page/index.html#demo=speaking
const demo = /demo=(\w+)/.exec(location.hash)?.[1];
if (demo) {
  document.documentElement.style.background = '#0b0b16';
  setTimeout(() => {
    const w = window as any;
    w.phantomOrb.set({ state: demo, visible: true, mood: demo === 'speaking' ? 'curious' : 'calm',
      caption: demo === 'thinking' ? 'What is the latest Rust version?' : demo === 'speaking' ? 'Rust 1.100 came out in November. Should I proceed?' : '',
      sources: demo === 'speaking' ? ['blog.rust-lang.org/2026/11/12/Rust-1.100.0'] : [] });
    setInterval(() => w.phantomOrb.level(demo === 'thinking' ? 0 : 0.35 + 0.3 * Math.sin(performance.now() / 180)), 33);
  }, 200);
}
createRoot(document.getElementById('root')!).render(<App />);
