// Props contract with src/video_engine_v2.py (build_reel_props). Keep both in sync.
// Every number that appears in a text field here was copied from the brief by the
// Python side; the templates never compute, round or animate numbers themselves.

export type SceneKind = 'hook' | 'source' | 'diagram' | 'stat' | 'cta';

export type Scene = {
  kind: SceneKind;
  from: number; // frame
  duration: number; // frames
};

export type CaptionWord = {
  text: string;
  startMs: number;
};

export type Caption = {
  text: string;
  startMs: number;
  endMs: number;
  words?: CaptionWord[]; // present when timed from the TTS word boundaries
};

export type Stat = {
  value: string; // verbatim token from the brief, e.g. "14.8%"
  label: string; // the brief sentence around it, shortened
};

export type ReelProps = {
  version: number;
  fps: number;
  width: number;
  height: number;
  durationInFrames: number;
  title: string;
  hook: string;
  points: string[];
  stats: Stat[];
  proofText: string;
  question: string;
  sourceHost: string;
  sourceImage: string | null; // file name inside the render's public dir
  sourceBackdrop?: string | null; // pre-blurred copy of sourceImage (optional)
  imageCredit: string;
  audio: string | null; // file name inside the render's public dir
  captions: Caption[];
  captionTiming?: "words" | "estimate";
  scenes: Scene[];
  handle: string;
  aiLabel: string;
};
