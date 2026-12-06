import React from 'react';
import {AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {COLORS, DEMI, FONT, HEAVY, MONO} from '../theme';
import {ReelProps} from '../types';

const DOT = (c: string) => (
  <div style={{width: 18, height: 18, borderRadius: 9, background: c, marginRight: 12}} />
);

// "How it works": the brief's own points as a code-window flow diagram.
export const DiagramScene: React.FC<{props: ReelProps; duration: number}> = ({props, duration}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const points = props.points.slice(0, 3);
  const step = Math.max(10, Math.floor((duration * 0.5) / Math.max(1, points.length)));
  const accents = [COLORS.teal, COLORS.violet, COLORS.pink];
  return (
    <AbsoluteFill style={{padding: '240px 60px 690px', justifyContent: 'center'}}>
      <div
        style={{
          borderRadius: 32,
          background: 'rgba(18,21,40,0.88)',
          boxShadow: `0 30px 80px rgba(0,0,0,0.5), 0 0 0 2px ${COLORS.teal}44`,
          overflow: 'hidden',
        }}
      >
        <div style={{display: 'flex', alignItems: 'center', padding: '22px 28px', background: 'rgba(255,255,255,0.04)'}}>
          {DOT(COLORS.pink)}
          {DOT(COLORS.violet)}
          {DOT(COLORS.teal)}
          <div style={{fontFamily: MONO, fontSize: 26, color: COLORS.muted, marginLeft: 14}}>how_it_works.md</div>
        </div>
        <div style={{padding: '34px 40px 40px'}}>
          {points.map((p, i) => {
            const s = spring({frame: frame - i * step, fps, config: {damping: 16}});
            const arrow = interpolate(frame - i * step, [6, 18], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
            return (
              <div key={i} style={{opacity: s, transform: `translateX(${(1 - s) * 40}px)`}}>
                <div style={{display: 'flex', alignItems: 'flex-start'}}>
                  <div
                    style={{
                      fontFamily: MONO,
                      fontWeight: 700,
                      fontSize: 30,
                      color: COLORS.ink,
                      background: accents[i % 3],
                      borderRadius: 12,
                      padding: '6px 14px',
                      marginRight: 22,
                      marginTop: 6,
                    }}
                  >
                    {String.fromCharCode(65 + i)}
                  </div>
                  <div style={{fontFamily: FONT, fontWeight: i === 0 ? HEAVY : DEMI, fontSize: 44, lineHeight: 1.2}}>
                    {p}
                  </div>
                </div>
                {i < points.length - 1 ? (
                  <div style={{position: 'relative', height: 84, marginLeft: 24}}>
                    <div
                      style={{
                        position: 'absolute',
                        top: 12,
                        left: 0,
                        width: 6,
                        height: 50 * arrow,
                        background: `linear-gradient(${accents[i % 3]}, ${accents[(i + 1) % 3]})`,
                        borderRadius: 3,
                      }}
                    />
                    <div
                      style={{
                        position: 'absolute',
                        top: 12 + 50 * arrow - 4,
                        left: -9,
                        width: 0,
                        height: 0,
                        borderLeft: '12px solid transparent',
                        borderRight: '12px solid transparent',
                        borderTop: `16px solid ${accents[(i + 1) % 3]}`,
                        opacity: arrow,
                      }}
                    />
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      </div>
    </AbsoluteFill>
  );
};
