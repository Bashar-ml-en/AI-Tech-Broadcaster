import React from 'react';
import {CalculateMetadataFunction, Composition} from 'remotion';
import {Reel} from './Reel';
import {ReelProps} from './types';
import sample from '../fixtures/sample-props.json';

const calculateMetadata: CalculateMetadataFunction<ReelProps> = ({props}) => ({
  durationInFrames: props.durationInFrames,
  fps: props.fps,
  width: props.width,
  height: props.height,
});

export const RemotionRoot: React.FC = () => (
  <Composition
    id="ReelV2"
    component={Reel}
    durationInFrames={(sample as ReelProps).durationInFrames}
    fps={30}
    width={1080}
    height={1920}
    defaultProps={sample as ReelProps}
    calculateMetadata={calculateMetadata}
  />
);
