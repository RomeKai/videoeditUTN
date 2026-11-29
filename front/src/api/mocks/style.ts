import type { MockClip, MockProject } from './db';

/** What a render reads from the project (VideoProject.RENDER_STYLE_FIELDS in the backend). */
export const RENDER_STYLE_FIELDS = [
  'editing_style', 'render_layout', 'pip_corner', 'trending_color', 'trending_text', 'aspect_ratio',
  'add_subtitles', 'subtitle_color', 'subtitle_size', 'subtitle_position', 'subtitle_words_per_segment',
  'use_facetracking', 'remove_silences',
  'gameplay_position', 'camera_selection_position', 'manual_camera_x', 'manual_camera_y', 'manual_camera_zoom',
] as const;

const COLOR_FIELDS = new Set<string>(['trending_color', 'subtitle_color']);
const LAYOUT_ONLY: Record<string, string> = { pip_corner: 'pip', trending_color: 'trending', trending_text: 'trending' };
const SUBTITLE_ONLY = ['subtitle_color', 'subtitle_size', 'subtitle_position', 'subtitle_words_per_segment'];

export type RenderStyle = Record<string, unknown>;

/** models.normalize_color: a hexadecimal color in capitals; anything else as it is. */
export function normalizeColor<T>(value: T): T {
  return (typeof value === 'string' && /^#[0-9a-fA-F]{3,8}$/.test(value.trim()) ? value.trim().toUpperCase() : value) as T;
}

/** VideoProject.render_style_value: the value as it is compared (#ff2d55 is #FF2D55). */
export function styleValue(name: string, value: unknown): unknown {
  return COLOR_FIELDS.has(name) ? normalizeColor(value) : value;
}

/** A style as it is stored: its colors in capitals (VideoProjectSerializer.validate_*_color). */
export function storedStyle<T extends Record<string, unknown>>(style: T): T {
  return Object.fromEntries(Object.entries(style).map(([name, value]) => [name, styleValue(name, value)])) as T;
}

/** VideoProject.render_style(). */
export function renderStyle(project: MockProject): RenderStyle {
  const row = project as unknown as Record<string, unknown>;
  return Object.fromEntries(RENDER_STYLE_FIELDS.map((name) => [name, styleValue(name, row[name])]));
}

/** VideoProject.effective_render_style: without the options of a layout it does not use and the look of subtitles that are off. */
function effective(style: RenderStyle): RenderStyle {
  const skipped = new Set(Object.keys(LAYOUT_ONLY).filter((name) => style.render_layout !== LAYOUT_ONLY[name]));
  if (style.add_subtitles === false) SUBTITLE_ONLY.forEach((name) => skipped.add(name));
  return Object.fromEntries(Object.entries(style).filter(([name]) => !skipped.has(name)));
}

/** VideoClip.style_outdated behind VideoClipSerializer.get_style_outdated: a delivered clip whose file has another style. */
export function styleOutdated(project: MockProject, clip: MockClip): boolean {
  if (clip.status !== 'completed' && clip.status !== 'published') return false;
  if (!clip.s3_object_key || !clip._renderedStyle) return false;
  const current = renderStyle(project);
  const rendered = Object.fromEntries(Object.entries(current).map(([name, value]) => [name, name in clip._renderedStyle! ? styleValue(name, clip._renderedStyle![name]) : value]));
  return JSON.stringify(effective(rendered)) !== JSON.stringify(effective(current));
}

/**
 * VideoProject.keep_rendered_style: before a style is saved without a render having delivered it, the clips
 * whose file has no style of its own keep the one the project has now.
 */
export function keepRenderedStyle(project: MockProject, changes: Record<string, unknown>): void {
  const current = renderStyle(project);
  if (!RENDER_STYLE_FIELDS.some((name) => name in changes && styleValue(name, changes[name]) !== current[name])) return;
  for (const clip of project.clips) if (clip.s3_object_key && !clip._renderedStyle) clip._renderedStyle = current;
}
