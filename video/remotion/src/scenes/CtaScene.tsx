import React from 'react';
import {AbsoluteFill, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {COLORS, DEMI, GRADIENT, HEAVY, fitFontSize} from '../theme';
import {ReelProps} from '../types';

export const CtaScene: React.FC<{props: ReelProps}> = ({props}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const s = spring({frame, fps, config: {damping: 14}});
  const s2 = spring({frame: frame - 10, fps, config: {damping: 12}});
  const qSize = fitFontSize(props.question, 936, 4, 78, 50);
  return (
    <AbsoluteFill style={{padding: '240px 72px 690px', justifyContent: 'center'}}>
      <div style={{fontWeight: DEMI, fontSize: 30, letterSpacing: 6, color: COLORS.pink, marginBottom: 26}}>
        YOUR TAKE?
      </div>
      <div style={{fontWeight: HEAVY, fontSize: qSize, lineHeight: 1.12, opacity: s, transform: `translateY(${(1 - s) * 40}px)`}}>
        {props.question}
      </div>
      <div
        style={{
          marginTop: 60,
          alignSelf: 'flex-start',
          padding: '26px 44px',
          borderRadius: 999,
          background: GRADIENT,
          color: COLORS.ink,
          fontWeight: HEAVY,
          fontSize: 54,
          transform: `scale(${0.85 + 0.15 * s2})`,
          opacity: s2,
        }}
      >
        Follow {props.handle}
      </div>
      {props.sourceHost ? (
        <div style={{marginTop: 30, fontWeight: DEMI, fontSize: 30, color: COLORS.muted}}>
          Source: {props.sourceHost}
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
