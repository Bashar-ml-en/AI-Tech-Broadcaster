import React from 'react';
import {AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {COLORS, DEMI, GRADIENT, HEAVY, fitFontSize} from '../theme';
import {ReelProps} from '../types';

// First 1.5 s: the title, big and bold, to stop the scroll.
export const HookScene: React.FC<{props: ReelProps}> = ({props}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const s = spring({frame, fps, config: {damping: 14, stiffness: 160}});
  const bar = interpolate(frame, [4, 24], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const size = fitFontSize(props.title, 936, 4, 132, 72);
  return (
    <AbsoluteFill style={{justifyContent: 'center', padding: '240px 72px 690px'}}>
      <div style={{fontWeight: DEMI, fontSize: 34, letterSpacing: 8, color: COLORS.teal, marginBottom: 28}}>
        NEW FROM THE SOURCE
      </div>
      <div
        style={{
          fontWeight: HEAVY,
          fontSize: size,
          lineHeight: 1.02,
          letterSpacing: -1.5,
          transform: `translateY(${(1 - s) * 60}px) scale(${0.94 + 0.06 * s})`,
          opacity: s,
        }}
      >
        {props.title}
      </div>
      <div style={{marginTop: 40, height: 14, width: `${bar * 100}%`, borderRadius: 7, background: GRADIENT}} />
    </AbsoluteFill>
  );
};
