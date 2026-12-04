import React, {useEffect, useState} from 'react';
import {
  AbsoluteFill,
  Html5Audio,
  Sequence,
  continueRender,
  delayRender,
  interpolate,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {COLORS, DEMI, FONT, HEAVY} from './theme';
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

const Backdrop: React.FC = () => {
  const frame = useCurrentFrame();
  const drift = (speed: number, amp: number) => Math.sin(frame / speed) * amp;
  return (
    <AbsoluteFill style={{backgroundColor: COLORS.ink, overflow: 'hidden'}}>
      <div
        style={{
          position: 'absolute',
          width: 1300,
          height: 1300,
          left: -420 + drift(90, 60),
          top: -380 + drift(120, 50),
          background: `radial-gradient(circle, ${COLORS.violet}55 0%, transparent 62%)`,
        }}
      />
      <div
        style={{
          position: 'absolute',
          width: 1200,
          height: 1200,
          right: -480 + drift(110, 70),
          bottom: -360 + drift(80, 40),
          background: `radial-gradient(circle, ${COLORS.teal}3d 0%, transparent 60%)`,
        }}
      />
      <div
        style={{
          position: 'absolute',
          width: 900,
          height: 900,
          right: -300,
          top: 520 + drift(140, 80),
          background: `radial-gradient(circle, ${COLORS.pink}26 0%, transparent 60%)`,
        }}
      />
      <AbsoluteFill
        style={{
          backgroundImage:
            'linear-gradient(rgba(255,255,255,0.035) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.035) 1px, transparent 1px)',
          backgroundSize: '72px 72px',
          backgroundPosition: `0 ${(frame * 0.6) % 72}px`,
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

const SceneFade: React.FC<{duration: number; children: React.ReactNode}> = ({duration, children}) => {
  const frame = useCurrentFrame();
  const opacity = interpolate(frame, [0, 8, duration - 8, duration], [0, 1, 1, 0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  return <AbsoluteFill style={{opacity}}>{children}</AbsoluteFill>;
};

export const Reel: React.FC<ReelProps> = (props) => {
  useFontsReady();
  const {fps} = useVideoConfig();
  return (
    <AbsoluteFill style={{fontFamily: FONT, color: COLORS.white}}>
      <Backdrop />
      {props.scenes.map((scene, i) => (
        <Sequence key={`${scene.kind}-${i}`} from={scene.from} durationInFrames={scene.duration} name={scene.kind}>
          <SceneFade duration={scene.duration}>{renderScene(scene, props)}</SceneFade>
        </Sequence>
      ))}
      <Chrome props={props} />
      <Captions captions={props.captions} fps={fps} hookFrames={props.scenes[0]?.duration ?? 45} />
      {props.audio ? <Html5Audio src={staticFile(props.audio)} /> : null}
    </AbsoluteFill>
  );
};
