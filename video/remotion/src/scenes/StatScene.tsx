import React from 'react';
import {AbsoluteFill, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {COLORS, DEMI, GRADIENT, HEAVY} from '../theme';
import {ReelProps, Stat} from '../types';

// Numbers appear exactly as written in the source: no count-up, no rounding,
// no derived figures. If the brief carries no numbers this scene is not scheduled.
// Figures from the same source sentence are grouped and the sentence is shown once.
const groupBySentence = (stats: Stat[]) => {
  const groups: {label: string; values: string[]}[] = [];
  for (const st of stats) {
    const g = groups.find((x) => x.label === st.label);
    if (g) g.values.push(st.value);
    else groups.push({label: st.label, values: [st.value]});
  }
  return groups;
};

export const StatScene: React.FC<{props: ReelProps}> = ({props}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const groups = groupBySentence(props.stats.slice(0, 3));
  const count = props.stats.slice(0, 3).length;
  const size = count === 1 ? 200 : count === 2 ? 150 : 124;
  let k = 0;
  return (
    <AbsoluteFill style={{padding: '240px 72px 690px', justifyContent: 'center'}}>
      <div style={{fontWeight: DEMI, fontSize: 30, letterSpacing: 6, color: COLORS.teal, marginBottom: 30}}>
        BY THE NUMBERS · FROM THE SOURCE
      </div>
      {groups.map((g, gi) => (
        <div key={gi} style={{marginBottom: 40}}>
          {g.values.map((v) => {
            const i = k++;
            const s = spring({frame: frame - i * 9, fps, config: {damping: 15}});
            return (
              <div
                key={v}
                style={{
                  fontWeight: HEAVY,
                  fontSize: size,
                  lineHeight: 1.04,
                  letterSpacing: -3,
                  opacity: s,
                  transform: `translateX(${(1 - s) * 50}px)`,
                  ...(i === 0
                    ? {backgroundImage: GRADIENT, WebkitBackgroundClip: 'text', backgroundClip: 'text', color: 'transparent'}
                    : {color: i === 1 ? COLORS.white : COLORS.violet}),
                }}
              >
                {v}
              </div>
            );
          })}
          <div
            style={{
              fontWeight: DEMI,
              fontSize: 36,
              lineHeight: 1.3,
              marginTop: 18,
              paddingLeft: 22,
              borderLeft: `6px solid ${COLORS.teal}`,
              color: COLORS.white,
              opacity: spring({frame: frame - 12, fps, config: {damping: 20}}),
            }}
          >
            {g.label}
          </div>
        </div>
      ))}
    </AbsoluteFill>
  );
};
