import React, {useEffect, useState} from 'react';
import {
  AbsoluteFill,
  Html5Audio,
  Sequence,
  continueRender,
  delayRender,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {COLORS, DEMI, FONT, GRADIENT, HEAVY} from './theme';
import {ReelProps, Scene} from './types';
import {HookScene} from './scenes/HookScene';
import {SourceScene} from './scenes/SourceScene';
import {DiagramScene} from './scenes/DiagramScene';
import {StatScene} from './scenes/StatScene';
import {CtaScene} from './scenes/CtaScene';
import {Captions} from './Captions';

const useFontsReady = () => {
  const [handle] = useState(() => delayRender('fonts'));
  useEffect(() => {
    Promise.all([
      document.fonts.load(`${HEAVY} 64px Inter`),
      document.fonts.load(`${DEMI} 64px Inter`),
      document.fonts.load(`${HEAVY} 64px "Avenir Next"`),
    ])
      .catch(() => undefined)
      .then(() => continueRender(handle));
  }, [handle]);
};

// Glows and grid move with transforms only, so Chrome composites them on the GPU
// (--gl=angle) instead of repainting 1080x1920 gradients every frame.
const Glow: React.FC<{size: number; x: number; y: number; color: string; stop: number}> = ({size, x, y, color, stop}) => (
  <div
    style={{
      position: 'absolute',
      left: 0,
      top: 0,
      width: size,
      height: size,
      transform: `translate3d(${x}px, ${y}px, 0)`,
      willChange: 'transform',
      background: `radial-gradient(circle, ${color} 0%, transparent ${stop}%)`,
    }}
  />
);

const Backdrop: React.FC = () => {
  const frame = useCurrentFrame();
  const drift = (speed: number, amp: number) => Math.sin(frame / speed) * amp;
  return (
    <AbsoluteFill style={{backgroundColor: COLORS.ink, overflow: 'hidden'}}>
      <Glow size={1300} x={-420 + drift(90, 60)} y={-380 + drift(120, 50)} color={`${COLORS.violet}55`} stop={62} />
      <Glow size={1200} x={1080 + 480 - 1200 - drift(110, 70)} y={1920 + 360 - 1200 - drift(80, 40)} color={`${COLORS.teal}3d`} stop={60} />
      <Glow size={900} x={1080 + 300 - 900} y={520 + drift(140, 80)} color={`${COLORS.pink}26`} stop={60} />
      <div
        style={{
          position: 'absolute',
          left: 0,
          top: -72,
          width: 1080,
          height: 1920 + 72,
          transform: `translate3d(0, ${(frame * 0.6) % 72}px, 0)`,
          willChange: 'transform',
          backgroundImage:
            'linear-gradient(rgba(255,255,255,0.035) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.035) 1px, transparent 1px)',
          backgroundSize: '72px 72px',
        }}
      />
    </AbsoluteFill>
  );
};

const Chrome: React.FC<{props: ReelProps}> = ({props}) => (
  <AbsoluteFill style={{fontFamily: FONT, color: COLORS.white}}>
    <div
      style={{
        position: 'absolute',
        top: 84,
        left: 72,
        right: 72,
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'center',
      }}
    >
      <div style={{fontWeight: HEAVY, fontSize: 34, letterSpacing: 6}}>
        ERA <span style={{color: COLORS.teal}}>OF</span> AI
      </div>
      {props.sourceHost ? (
        <div
          style={{
            fontWeight: DEMI,
            fontSize: 26,
            padding: '10px 22px',
            borderRadius: 999,
            border: `2px solid ${COLORS.teal}88`,
            color: COLORS.teal,
          }}
        >
          {props.sourceHost}
        </div>
      ) : null}
    </div>
    <div
      style={{
        position: 'absolute',
        top: 150,
        left: 72,
        right: 72,
        textAlign: 'left',
        fontWeight: DEMI,
        fontSize: 24,
        color: COLORS.muted,
        letterSpacing: 1,
      }}
    >
      {props.aiLabel}
    </div>
  </AbsoluteFill>
);

const renderScene = (scene: Scene, props: ReelProps) => {
  switch (scene.kind) {
    case 'hook':
      return <HookScene props={props} />;
    case 'source':
      return <SourceScene props={props} duration={scene.duration} />;
    case 'diagram':
      return <DiagramScene props={props} duration={scene.duration} />;
    case 'stat':
      return <StatScene props={props} />;
    case 'cta':
      return <CtaScene props={props} />;
    default:
      return null;
  }
};

// Scenes slide up into place and fade out, instead of a plain cross-fade.
const SceneFade: React.FC<{duration: number; instant?: boolean; children: React.ReactNode}> = ({duration, instant, children}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const enter = instant ? 1 : spring({frame, fps, config: {damping: 18, stiffness: 140}, durationInFrames: 14});
  const exit = interpolate(frame, [duration - 7, duration], [1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill
      style={{
        opacity: Math.min(enter * 1.3, 1) * exit,
        transform: `translate3d(0, ${(1 - enter) * 48 - (1 - exit) * 24}px, 0) scale(${0.985 + 0.015 * enter})`,
      }}
    >
      {children}
    </AbsoluteFill>
  );
};

// Thin progress bar along the top edge: shows how much of the reel is left.
const Progress: React.FC = () => {
  const frame = useCurrentFrame();
  const {durationInFrames} = useVideoConfig();
  return (
    <div style={{position: 'absolute', top: 0, left: 0, right: 0, height: 8, background: 'rgba(255,255,255,0.08)'}}>
      <div
        style={{
          height: '100%',
          width: '100%',
          transformOrigin: 'left center',
          transform: `scaleX(${(frame + 1) / durationInFrames})`,
          background: GRADIENT,
        }}
      />
    </div>
  );
};

export const Reel: React.FC<ReelProps> = (props) => {
  useFontsReady();
  const {fps} = useVideoConfig();
  return (
    <AbsoluteFill style={{fontFamily: FONT, color: COLORS.white}}>
      <Backdrop />
      {props.scenes.map((scene, i) => (
        <Sequence key={`${scene.kind}-${i}`} from={scene.from} durationInFrames={scene.duration} name={scene.kind}>
          <SceneFade duration={scene.duration} instant={scene.kind === 'hook'}>{renderScene(scene, props)}</SceneFade>
        </Sequence>
      ))}
      <Chrome props={props} />
      <Progress />
      <Captions captions={props.captions} fps={fps} hookFrames={props.scenes[0]?.duration ?? 45} />
      {props.audio ? <Html5Audio src={staticFile(props.audio)} /> : null}
    </AbsoluteFill>
  );
};
