import type { BrandKit } from '@/api/contracts/brandkits';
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
/**
 * What a render applies of the project's brand kit (VideoProject.KIT_STYLE_FIELDS): its font, its two
 * subtitle colors and its logo. The name, the accent, the secondary font, the intro and the outro are not drawn.
 */
export const KIT_STYLE_FIELDS = ['kit_font', 'kit_primary_color', 'kit_secondary_color', 'kit_logo'] as const;
/** VideoProject.DEFAULT_SUBTITLE_COLOR: with it the person chose none, and the kit's primary color is the text color. */
export const DEFAULT_SUBTITLE_COLOR = '#FFFF00';
const SUBTITLE_ONLY = ['subtitle_color', 'subtitle_size', 'subtitle_position', 'subtitle_words_per_segment', 'kit_font', 'kit_primary_color', 'kit_secondary_color'];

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

/** VideoProject.kit_render_style: what a render applies of `kit`; every value empty without one. */
export function kitRenderStyle(kit: BrandKit | null | undefined): RenderStyle {
  if (!kit) return Object.fromEntries(KIT_STYLE_FIELDS.map((name) => [name, '']));
  return {
    kit_font: kit.font_unusable ? '' : (kit.primary_font ?? ''),
    kit_primary_color: normalizeColor(kit.primary_color) ?? '',
    kit_secondary_color: normalizeColor(kit.secondary_color) ?? '',
    kit_logo: kit.logo_unusable ? '' : (kit.watermark_logo ?? ''),
  };
}

/**
 * VideoProject.render_style(changes): the style a render reads now, or the one it would read with `changes`
 * (style fields, and `brand_kit` as the kit itself or null). `kits`: the brand kits of the mock database.
 */
export function renderStyle(project: MockProject, kits: BrandKit[], changes: Record<string, unknown> = {}): RenderStyle {
  const row = project as unknown as Record<string, unknown>;
  const kit = 'brand_kit' in changes ? (changes.brand_kit as BrandKit | null) : kits.find((item) => item.id === project.brand_kit);
  return {
    ...Object.fromEntries(RENDER_STYLE_FIELDS.map((name) => [name, styleValue(name, name in changes ? changes[name] : row[name])])),
    ...kitRenderStyle(kit),
  };
}

/**
 * VideoProject.effective_render_style: without the options of a layout it does not use and the look of subtitles
 * that are off (the kit's font and colors among it; its logo always counts). The text color is the one drawn: the
 * kit's primary color when the project keeps the default subtitle color.
 */
function effective(style: RenderStyle): RenderStyle {
  const skipped = new Set(Object.keys(LAYOUT_ONLY).filter((name) => style.render_layout !== LAYOUT_ONLY[name]));
  if (style.add_subtitles === false) SUBTITLE_ONLY.forEach((name) => skipped.add(name));
  const result = Object.fromEntries(Object.entries(style).filter(([name]) => !skipped.has(name)));
  if ('kit_primary_color' in result) {
    const kitColor = result.kit_primary_color;
    delete result.kit_primary_color;
    if (kitColor && result.subtitle_color === DEFAULT_SUBTITLE_COLOR) result.subtitle_color = kitColor;
  }
  return result;
}

/** Two styles that give the same video (what `brand_kit_not_rendered` and `style_outdated` compare). */
export function sameVideo(a: RenderStyle, b: RenderStyle): boolean {
  return JSON.stringify(effective(a)) === JSON.stringify(effective(b));
}

/** VideoClip.style_outdated behind VideoClipSerializer.get_style_outdated: a delivered clip whose file has another style. */
export function styleOutdated(project: MockProject, clip: MockClip, kits: BrandKit[]): boolean {
  if (clip.status !== 'completed' && clip.status !== 'published') return false;
  if (!clip.s3_object_key || !clip._renderedStyle) return false;
  const current = renderStyle(project, kits);
  const rendered = Object.fromEntries(Object.entries(current).map(([name, value]) => [name, name in clip._renderedStyle! ? styleValue(name, clip._renderedStyle![name]) : value]));
  return !sameVideo(rendered, current);
}

/**
 * VideoProject.keep_rendered_style: before a style is saved without a render having delivered it, the clips
 * whose file has no style of its own keep the one the project has now.
 */
export function keepRenderedStyle(project: MockProject, kits: BrandKit[], changes: Record<string, unknown>): void {
  const current = renderStyle(project, kits);
  const wanted = renderStyle(project, kits, changes);
  // A field of the style, or a kit that draws something else (never the kit for its own sake).
  if (!RENDER_STYLE_FIELDS.some((name) => wanted[name] !== current[name]) && sameVideo(wanted, current)) return;
  const legacy = legacyRenderStyle(project, kits);
  for (const clip of project.clips) if (clip.s3_object_key && !clip._renderedStyle) clip._renderedStyle = legacy;
}

/** VideoProject.legacy_render_style: the style of a file from before each render kept its own, without a kit (none drew one then). */
export function legacyRenderStyle(project: MockProject, kits: BrandKit[]): RenderStyle {
  return { ...renderStyle(project, kits), ...kitRenderStyle(null) };
}

/**
 * ProjectRerenderView._a_clip_lacks_the_kit: a delivered file that was not drawn with the kit of `wanted`
 * (from before the kit was drawn, or rendered with another one). The same kit then gives another video.
 */
export function aClipLacksTheKit(project: MockProject, wanted: RenderStyle): boolean {
  const blank = kitRenderStyle(null);
  return project.clips.some((clip) => {
    if (!clip.s3_object_key || (clip.status !== 'completed' && clip.status !== 'published')) return false;
    const had = clip._renderedStyle ?? {};
    const drawn = { ...wanted, ...Object.fromEntries(KIT_STYLE_FIELDS.map((name) => [name, name in had ? had[name] : blank[name]])) };
    return !sameVideo(drawn, wanted);
  });
}

/**
 * brand_kit_service.keep_rendered_style_of_projects: before a kit changes or is deleted, the clips of its projects
 * whose file has no style of its own keep the one those projects read now.
 */
export function keepRenderedStyleOfKit(projects: MockProject[], kits: BrandKit[], kitId: string): void {
  for (const project of projects) {
    if (project.brand_kit !== kitId) continue;
    const legacy = legacyRenderStyle(project, kits);
    for (const clip of project.clips) if (clip.s3_object_key && !clip._renderedStyle) clip._renderedStyle = legacy;
  }
}
