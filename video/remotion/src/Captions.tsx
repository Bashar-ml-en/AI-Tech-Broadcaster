import React from 'react';
import {interpolate, useCurrentFrame} from 'remotion';
import {COLORS, FONT, HEAVY} from './theme';
import {Caption, CaptionWord} from './types';

// The word being spoken turns teal and lifts slightly (only with word-exact timing).
const KaraokeWords: React.FC<{words: CaptionWord[]; ms: number}> = ({words, ms}) => {
  let current = -1;
  words.forEach((w, i) => {
    if (w.startMs <= ms) current = i;
  });
  return (
    <>
      {words.map((w, i) => {
        const on = i === current;
        const lift = on ? interpolate(ms - w.startMs, [0, 90], [0, 1], {extrapolateRight: 'clamp'}) : 0;
        return (
          <span
            key={i}
            style={{
              display: 'inline-block',
              color: on ? COLORS.teal : COLORS.white,
              padding: '0 0.14em',
              transformOrigin: 'center bottom',
              transform: `translateY(${-5 * lift}px) scale(${1 + 0.04 * lift})`,
            }}
          >
            {w.text}
          </span>
        );
      })}
    </>
  );
};

// Burned-in captions: one short phrase at a time, timed to the narration.
// Band sits above the Reels/TikTok bottom UI (safe zone ends ~1500 px).
export const Captions: React.FC<{captions: Caption[]; fps: number; hookFrames: number}> = ({captions, fps}) => {
  const frame = useCurrentFrame();
  const ms = (frame / fps) * 1000;
  const active = captions.find((c) => ms >= c.startMs && ms < c.endMs);
  if (!active) return null;
  const local = ms - active.startMs;
  const pop = interpolate(local, [0, 120], [0.92, 1], {extrapolateRight: 'clamp'});
  const opacity = interpolate(local, [0, 80], [0, 1], {extrapolateRight: 'clamp'});
  return (
    <div
      style={{
        position: 'absolute',
        left: 70,
        right: 70,
        top: 1270,
        height: 230,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    >
      <div
        style={{
          fontFamily: FONT,
          fontWeight: HEAVY,
          fontSize: 64,
          lineHeight: 1.12,
          textAlign: 'center',
          color: COLORS.white,
          padding: '18px 30px',
          borderRadius: 22,
          background: 'rgba(10,12,22,0.72)',
          boxShadow: `0 0 0 3px ${COLORS.teal}55`,
          transform: `scale(${pop})`,
          opacity,
          textShadow: '0 4px 18px rgba(0,0,0,0.5)',
        }}
      >
        {active.words && active.words.length ? <KaraokeWords words={active.words} ms={ms} /> : active.text}
      </div>
    </div>
  );
};
