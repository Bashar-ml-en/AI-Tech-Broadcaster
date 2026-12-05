import React from 'react';
import {AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {COLORS, DEMI, GRADIENT, HEAVY, fitFontSize} from '../theme';
import {ReelProps} from '../types';

// First 1.5 s: the title lands word by word, big and bold, to stop the scroll.
// The whole title is on screen by ~0.8 s even for long titles.
export const HookScene: React.FC<{props: ReelProps}> = ({props}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const words = props.title.split(/\s+/).filter(Boolean);
  const stagger = Math.max(1, Math.min(3, Math.floor(18 / Math.max(1, words.length))));
  const size = fitFontSize(props.title, 936, 4, 132, 72);
  const kicker = 1; // visible from frame 0 (first frame is often the thumbnail)
  const lastIn = Math.max(0, words.length * stagger - 6);
  const bar = interpolate(frame, [lastIn, lastIn + 14], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill style={{justifyContent: 'center', padding: '240px 72px 690px'}}>
      <div
        style={{
          fontWeight: DEMI,
          fontSize: 34,
          letterSpacing: 8,
          color: COLORS.teal,
          marginBottom: 28,
          opacity: kicker,
          transform: `translateX(${(1 - kicker) * -30}px)`,
        }}
      >
        NEW FROM THE SOURCE
      </div>
      <div style={{fontWeight: HEAVY, fontSize: size, lineHeight: 1.02, letterSpacing: -1.5}}>
        {words.map((w, i) => {
          const s = spring({frame: frame + 6 - i * stagger, fps, config: {damping: 13, stiffness: 190}});
          return (
            <span
              key={i}
              style={{
                display: 'inline-block',
                marginRight: '0.24em',
                opacity: Math.min(1, s * 1.4),
                transform: `translateY(${(1 - s) * 70}px) rotate(${(1 - s) * 4}deg)`,
              }}
            >
              {w}
            </span>
          );
        })}
      </div>
      <div style={{marginTop: 40, height: 14, width: `${bar * 100}%`, borderRadius: 7, background: GRADIENT}} />
    </AbsoluteFill>
  );
};
