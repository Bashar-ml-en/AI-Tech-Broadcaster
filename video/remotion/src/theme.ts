import '@fontsource/inter/600.css';
import '@fontsource/inter/800.css';

export const COLORS = {
  ink: '#0A0C16',
  inkSoft: '#121528',
  teal: '#2DE2C8',
  violet: '#8B5CF6',
  pink: '#EC4899',
  white: '#FFFFFF',
  muted: 'rgba(255,255,255,0.62)',
};

// Avenir Next (macOS system font) first; Inter is bundled (OFL, via @fontsource) as the fallback.
export const FONT = '"Avenir Next", "Inter", "Helvetica Neue", Arial, sans-serif';
export const MONO = '"SF Mono", Menlo, "JetBrains Mono", monospace';
export const HEAVY = 800; // Avenir Next Heavy / Inter ExtraBold
export const DEMI = 600; // Avenir Next Demi Bold / Inter SemiBold

export const GRADIENT = `linear-gradient(90deg, ${COLORS.teal}, ${COLORS.violet} 55%, ${COLORS.pink})`;

/** Font size that keeps `text` within roughly `lines` lines of `width` px. */
export const fitFontSize = (text: string, width: number, lines: number, max: number, min: number) => {
  // Heavy sans averages ~0.58em per character; 0.9 leaves room for word wrapping.
  const size = (0.9 * width * lines) / (Math.max(1, text.length) * 0.58);
  return Math.round(Math.max(min, Math.min(max, size)));
};
