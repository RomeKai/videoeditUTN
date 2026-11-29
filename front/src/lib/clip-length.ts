import type { ClipLength } from '@/api/contracts/projects';

/**
 * Seconds of each choice of «Duración de los clips» (back/apps/videos/services/ai/clip_length.py · CLIP_LENGTH_RANGES).
 * `short`, `medium` and `long` are fixed in the backend. `auto` is its settings AI_CLIP_MIN/MAX_SECONDS, whose
 * defaults are these: the API does not send them, so every text about `auto` says «aprox.» (CLIP_LENGTH_APPROXIMATE).
 */
export const CLIP_LENGTH_SECONDS: Record<ClipLength, { min: number; max: number }> = {
  auto: { min: 15, max: 60 },
  short: { min: 15, max: 30 },
  medium: { min: 30, max: 60 },
  long: { min: 60, max: 90 },
};

/** The choices whose seconds are the backend's defaults, not a fixed range: shown as approximate. */
export const CLIP_LENGTH_APPROXIMATE: ReadonlySet<ClipLength> = new Set(['auto']);

export const CLIP_LENGTHS: readonly ClipLength[] = ['auto', 'short', 'medium', 'long'];

export const CLIP_LENGTH_LABEL: Record<ClipLength, string> = {
  auto: 'Automática',
  short: 'Cortos',
  medium: 'Medios',
  long: 'Largos',
};

/** "15–30 s"; for «Automática», "aprox. 15–60 s". */
export function clipLengthRange(value: ClipLength): string {
  const { min, max } = CLIP_LENGTH_SECONDS[value];
  return `${CLIP_LENGTH_APPROXIMATE.has(value) ? 'aprox. ' : ''}${min}–${max} s`;
}

/** The option as the form shows it: "Automática", "Cortos 15–30 s". */
export function clipLengthOption(value: ClipLength): string {
  return value === 'auto' ? CLIP_LENGTH_LABEL.auto : `${CLIP_LENGTH_LABEL[value]} ${clipLengthRange(value)}`;
}

export function isClipLength(value: unknown): value is ClipLength {
  return typeof value === 'string' && (CLIP_LENGTHS as readonly string[]).includes(value);
}
