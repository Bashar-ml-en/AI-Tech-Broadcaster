import React from 'react';
import {AbsoluteFill, Img, interpolate, staticFile, useCurrentFrame} from 'remotion';
import {COLORS, DEMI, HEAVY} from '../theme';
import {ReelProps} from '../types';

// Slow Ken Burns pan over the official source image (passed in, never generated).
// The whole image stays visible: a blurred copy fills the card behind it.
export const SourceScene: React.FC<{props: ReelProps; duration: number}> = ({props, duration}) => {
  const frame = useCurrentFrame();
  if (!props.sourceImage) return null;
  const src = staticFile(props.sourceImage);
  const t = interpolate(frame, [0, duration], [0, 1], {extrapolateRight: 'clamp'});
  const scale = 1.0 + 0.14 * t;
  const panX = interpolate(t, [0, 1], [-2.5, 2.5]);
  const panY = interpolate(t, [0, 1], [1.5, -1.5]);
  return (
    <AbsoluteFill style={{padding: '240px 60px 690px', justifyContent: 'center'}}>
      <div style={{fontWeight: DEMI, fontSize: 30, letterSpacing: 6, color: COLORS.teal, marginBottom: 22}}>
        FROM THE OFFICIAL ANNOUNCEMENT
      </div>
      <div
        style={{
          position: 'relative',
          height: 760,
          borderRadius: 36,
          overflow: 'hidden',
          boxShadow: `0 30px 80px rgba(0,0,0,0.55), 0 0 0 3px ${COLORS.violet}66`,
          background: COLORS.inkSoft,
        }}
      >
        {props.sourceBackdrop ? (
          // Pre-blurred once in Python: a per-frame CSS blur is the costliest effect in the reel.
          <Img
            src={staticFile(props.sourceBackdrop)}
            style={{position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'cover'}}
          />
        ) : (
          <Img
            src={src}
            style={{
              position: 'absolute',
              inset: -40,
              width: 'calc(100% + 80px)',
              height: 'calc(100% + 80px)',
              objectFit: 'cover',
              filter: 'blur(28px) brightness(0.55)',
            }}
          />
        )}
        <Img
          src={src}
          style={{
            position: 'absolute',
            inset: 0,
            width: '100%',
            height: '100%',
            objectFit: 'contain',
            transform: `scale(${scale}) translate3d(${panX}%, ${panY}%, 0)`,
            willChange: 'transform',
          }}
        />
      </div>
      {props.imageCredit ? (
        <div style={{marginTop: 18, fontWeight: HEAVY, fontSize: 24, color: COLORS.muted}}>{props.imageCredit}</div>
      ) : null}
    </AbsoluteFill>
  );
};
