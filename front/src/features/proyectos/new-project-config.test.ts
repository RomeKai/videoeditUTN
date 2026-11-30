import { describe, expect, it } from 'vitest';
import { CLIP_LENGTH_SECONDS, CLIP_LENGTHS, clipLengthOption } from '@/lib/clip-length';
import {
  DEFAULT_CONFIG,
  MANUAL_CAMERA_DEFAULT,
  PRESETS,
  BASE_LAYOUTS,
  allowedLayout,
  availableLayouts,
  buildCreateBody,
  buildPromptBody,
  configFromProject,
  followsFaces,
  loadLastConfig,
  manualCameraActive,
  matchesPreset,
  presetValuesOf,
  sanitizeConfig,
  saveLastConfig,
  subtitlesSummary,
  titleFromFileName,
  type ProjectConfig,
} from './new-project-config';

const file = { kind: 'file', file: new Blob(['x']), title: 'Podcast' } as const;
const link = { kind: 'link', url: 'https://youtu.be/abc', title: 'Video' } as const;
const config = (patch: Partial<ProjectConfig> = {}): ProjectConfig => ({ ...DEFAULT_CONFIG, ...patch });

describe('buildCreateBody', () => {
  it('manda el archivo con la configuración elegida', () => {
    const body = buildCreateBody(file, config({ render_resolution: '1080p', max_clips: 12, selection_criteria: '  consejos  ', use_seo: true }));
    expect(body.source_file).toBe(file.file);
    expect(body.video_url).toBeUndefined();
    expect(body).toMatchObject({ title: 'Podcast', project_type: 'repurpose', render_resolution: '1080p', max_clips: 12, selection_criteria: 'consejos', use_seo: true, auto_render_bypass: false });
  });

  it('un link siempre va en 720p', () => {
    const body = buildCreateBody(link, config({ render_resolution: '4K' }));
    expect(body).toMatchObject({ video_url: link.url, render_resolution: '720p' });
    expect(body.source_file).toBeUndefined();
  });

  it('el video completo no manda las opciones de clips', () => {
    const body = buildCreateBody(file, config({ project_type: 'single_edit', auto_render_bypass: true }));
    expect(body.project_type).toBe('single_edit');
    expect(body).not.toHaveProperty('max_clips');
    expect(body).not.toHaveProperty('selection_criteria');
    expect(body).not.toHaveProperty('auto_render_bypass');
  });

  it('Quien habla siempre sigue caras', () => {
    expect(buildCreateBody(file, config({ render_layout: 'active', use_facetracking: false })).use_facetracking).toBe(true);
    expect(buildCreateBody(file, config({ render_layout: 'fill', use_facetracking: false })).use_facetracking).toBe(false);
  });

  it('Dividido manda posición del gameplay, lado de la cámara y cámara manual', () => {
    const body = buildCreateBody(
      file,
      config({ render_layout: 'split', gameplay_position: 'left', camera_selection_position: 'right', manual_camera: true, manual_camera_x: 0.3, manual_camera_y: 0.6, manual_camera_zoom: 2 }),
    );
    expect(body).toMatchObject({ gameplay_position: 'left', camera_selection_position: 'right', manual_camera_x: 0.3, manual_camera_y: 0.6, manual_camera_zoom: 2 });
  });

  it('Versus manda solo la cámara manual', () => {
    const body = buildCreateBody(file, config({ render_layout: 'versus', gameplay_position: 'left', manual_camera: true, manual_camera_zoom: 1.5 }));
    expect(body.manual_camera_zoom).toBe(1.5);
    expect(body).not.toHaveProperty('gameplay_position');
    expect(body).not.toHaveProperty('camera_selection_position');
  });

  it('con la cámara manual apagada viajan sus valores por defecto', () => {
    const body = buildCreateBody(file, config({ render_layout: 'split', manual_camera: false, manual_camera_x: 0.9, manual_camera_zoom: 3 }));
    expect(body).toMatchObject({ manual_camera_x: MANUAL_CAMERA_DEFAULT.x, manual_camera_y: MANUAL_CAMERA_DEFAULT.y, manual_camera_zoom: MANUAL_CAMERA_DEFAULT.zoom });
  });

  it('Reacción manda lo mismo que Dividido', () => {
    const body = buildCreateBody(file, config({ render_layout: 'reaction', gameplay_position: 'right', camera_selection_position: 'left' }));
    expect(body).toMatchObject({ gameplay_position: 'right', camera_selection_position: 'left', manual_camera_zoom: MANUAL_CAMERA_DEFAULT.zoom });
  });

  it('PiP manda la esquina y el lado de la cámara, sin posición del gameplay', () => {
    const body = buildCreateBody(file, config({ render_layout: 'pip', pip_corner: 'top-left', camera_selection_position: 'right' }));
    expect(body).toMatchObject({ pip_corner: 'top-left', camera_selection_position: 'right' });
    expect(body).not.toHaveProperty('gameplay_position');
  });

  it('Podcast manda solo la cámara manual', () => {
    const body = buildCreateBody(file, config({ render_layout: 'podcast', manual_camera: true, manual_camera_y: 0.4 }));
    expect(body.manual_camera_y).toBe(0.4);
    expect(body).not.toHaveProperty('camera_selection_position');
  });

  it('Trending manda su color y su texto, sin espacios de más', () => {
    const body = buildCreateBody(file, config({ render_layout: 'trending', trending_color: '#00C2FF', trending_text: '  Mirá esto  ' }));
    expect(body).toMatchObject({ trending_color: '#00C2FF', trending_text: 'Mirá esto' });
    expect(body).not.toHaveProperty('manual_camera_zoom');
    expect(buildCreateBody(file, config({ render_layout: 'fill', trending_text: 'x' }))).not.toHaveProperty('trending_text');
  });

  it('los otros layouts no mandan nada del bloque Avanzado', () => {
    const body = buildCreateBody(file, config({ render_layout: 'fill', manual_camera: true, manual_camera_zoom: 3 }));
    expect(body).not.toHaveProperty('manual_camera_zoom');
    expect(body).not.toHaveProperty('gameplay_position');
  });

  it('sin brand kit no manda el campo', () => {
    expect(buildCreateBody(file, config({ brand_kit: null }))).not.toHaveProperty('brand_kit');
  });
});

describe('duración de los clips', () => {
  it('sin el setting del backend, `clip_length` no viaja nunca', () => {
    for (const clip_length of ['auto', 'short', 'medium', 'long'] as const) {
      expect(buildCreateBody(file, config({ clip_length }))).not.toHaveProperty('clip_length');
      expect(buildCreateBody(file, config({ clip_length }), { clipLengthEnabled: false })).not.toHaveProperty('clip_length');
    }
    // The body of before, field by field: nothing new without the setting.
    expect(buildCreateBody(file, config({ clip_length: 'long' }))).toEqual(buildCreateBody(file, config()));
  });

  it('con el setting, viaja la elección; «Automática» es no mandar nada', () => {
    const enabled = { clipLengthEnabled: true };
    expect(buildCreateBody(file, config({ clip_length: 'short' }), enabled)).toMatchObject({ clip_length: 'short' });
    expect(buildCreateBody(link, config({ clip_length: 'long' }), enabled)).toMatchObject({ clip_length: 'long' });
    expect(buildCreateBody(file, config({ clip_length: 'auto' }), enabled)).not.toHaveProperty('clip_length');
  });

  it('el video completo no la manda: no tiene clips que elegir', () => {
    expect(buildCreateBody(file, config({ project_type: 'single_edit', clip_length: 'long' }), { clipLengthEnabled: true })).not.toHaveProperty('clip_length');
  });

  it('se recuerda con la última configuración y un valor desconocido vuelve a «Automática»', () => {
    saveLastConfig('u-dur', config({ clip_length: 'medium' }));
    expect(loadLastConfig('u-dur')?.clip_length).toBe('medium');
    expect(sanitizeConfig({ clip_length: 'eterno' })?.clip_length).toBe('auto');
    expect(sanitizeConfig({})?.clip_length).toBe('auto');
  });

  it('las opciones dicen sus segundos, los mismos que usa el backend', () => {
    expect(CLIP_LENGTHS.map(clipLengthOption)).toEqual(['Automática', 'Cortos 15–30 s', 'Medios 30–60 s', 'Largos 60–90 s']);
    expect(CLIP_LENGTH_SECONDS).toEqual({ auto: { min: 15, max: 60 }, short: { min: 15, max: 30 }, medium: { min: 30, max: 60 }, long: { min: 60, max: 90 } });
  });
});

describe('contrato', () => {
  it('add_subtitles viaja siempre, también apagado', () => {
    expect(buildCreateBody(file, config({ add_subtitles: false }))).toHaveProperty('add_subtitles', false);
    expect(buildCreateBody(link, config({ add_subtitles: true }))).toHaveProperty('add_subtitles', true);
  });

  it('un color que no es hexadecimal no llega al formulario', () => {
    const project = { ...config(), metadata: {}, subtitle_color: 'amarillo', manual_camera_x: 0.5, manual_camera_y: 0.2, manual_camera_zoom: 1 } as unknown as Parameters<typeof configFromProject>[0];
    expect(configFromProject(project).subtitle_color).toBe(DEFAULT_CONFIG.subtitle_color);
    expect(configFromProject({ ...project, subtitle_color: '#fa0' }).subtitle_color).toBe('#FFAA00');
  });
});

describe('buildPromptBody', () => {
  it('manda solo el video y el SEO: el resto lo decide la IA', () => {
    expect(Object.keys(buildPromptBody(link, true)).sort()).toEqual(['title', 'use_seo', 'video_url']);
  });
});

describe('cámara manual', () => {
  it('está apagada mientras tenga sus valores por defecto', () => {
    expect(manualCameraActive(config({ render_layout: 'split', manual_camera: true }))).toBe(false);
    expect(manualCameraActive(config({ render_layout: 'split', manual_camera: true, manual_camera_zoom: 1.2 }))).toBe(true);
    expect(manualCameraActive(config({ render_layout: 'fill', manual_camera: true, manual_camera_zoom: 1.2 }))).toBe(false);
  });
});

describe('puntos de partida', () => {
  it('cada preset define estilo, layout, subtítulos e inteligencia', () => {
    expect(PRESETS.map((preset) => preset.title)).toEqual(['Podcast', 'Gaming', 'Clase', 'Vlog']);
    for (const preset of PRESETS) {
      const applied = config(preset.values);
      expect(matchesPreset(applied, preset.values)).toBe(true);
      expect(matchesPreset({ ...applied, subtitle_words_per_segment: 7 }, preset.values)).toBe(false);
      expect(presetValuesOf(applied)).toEqual(preset.values);
    }
  });

  it('resume los subtítulos en una línea', () => {
    expect(subtitlesSummary(config({ subtitle_size: 'large', subtitle_color: '#FFFF00' }))).toBe('Activados · grandes · abajo · amarillo · 3 palabras por línea');
    expect(subtitlesSummary(config({ add_subtitles: false }))).toBe('Desactivados');
    expect(subtitlesSummary(config({ subtitle_color: '#F4F1EA', subtitle_words_per_segment: 1 }), '#f4f1ea')).toContain('color del brand kit · 1 palabra por línea');
  });
});

describe('última configuración', () => {
  it('se guarda por usuario y vuelve sin el criterio, el tipo de proyecto ni «Renderizar sin revisar»', () => {
    saveLastConfig('u1', config({ project_type: 'single_edit', selection_criteria: 'algo', render_layout: 'versus', max_clips: 14, use_seo: true, auto_render_bypass: true }));
    expect(loadLastConfig('u2')).toBeNull();
    expect(loadLastConfig('u1')).toMatchObject({ project_type: 'repurpose', selection_criteria: '', render_layout: 'versus', max_clips: 14, use_seo: true, auto_render_bypass: false });
    expect(sanitizeConfig({ auto_render_bypass: true })?.auto_render_bypass).toBe(false);
  });

  it('descarta lo que ya no es válido', () => {
    const clean = sanitizeConfig({ render_layout: 'inventado', max_clips: 99, manual_camera_zoom: 9, subtitle_color: 'rojo', aspect_ratio: '1:1' });
    expect(clean).toMatchObject({ render_layout: 'fill', max_clips: 20, manual_camera_zoom: 4, subtitle_color: DEFAULT_CONFIG.subtitle_color, aspect_ratio: '1:1' });
    expect(sanitizeConfig('nada')).toBeNull();
    window.localStorage.setItem('oc.nuevo-proyecto.config.u3', '{roto');
    expect(loadLastConfig('u3')).toBeNull();
  });
});

describe('titleFromFileName', () => {
  it('saca la extensión', () => {
    expect(titleFromFileName('podcast-ep42.mp4')).toBe('podcast-ep42');
    expect(titleFromFileName('.mp4')).toBe('.mp4');
  });
});

describe('opciones de los layouts nuevos', () => {
  it('se recuerdan saneadas', () => {
    const restored = sanitizeConfig({ ...DEFAULT_CONFIG, render_layout: 'trending', pip_corner: 'middle', trending_color: 'rojo', trending_text: 'x'.repeat(80) });
    expect(restored?.render_layout).toBe('trending');
    expect(restored?.pip_corner).toBe('bottom-right');
    expect(restored?.trending_color).toBe(DEFAULT_CONFIG.trending_color);
    expect(restored?.trending_text).toHaveLength(60);
  });

  it('la cámara manual cuenta en Reacción, Podcast y PiP', () => {
    for (const render_layout of ['reaction', 'podcast', 'pip'] as const) {
      expect(manualCameraActive(config({ render_layout, manual_camera: true, manual_camera_zoom: 1.2 }))).toBe(true);
    }
    expect(manualCameraActive(config({ render_layout: 'trending', manual_camera: true, manual_camera_zoom: 1.2 }))).toBe(false);
  });

  it('«Automático (IA)» se ofrece solo si el backend lo tiene prendido, junto con «Zoom guiado (IA)»', () => {
    expect(availableLayouts(false, false)).toEqual([...BASE_LAYOUTS]);
    expect(availableLayouts(false, true)).toEqual(['auto', ...BASE_LAYOUTS]);
    expect(availableLayouts(true, true)).toEqual(['auto', ...BASE_LAYOUTS, 'guided_zoom']);
    // Una configuración copiada con `auto` vuelve al layout por defecto donde no se ofrece.
    expect(allowedLayout('auto', true, false)).toBe(DEFAULT_CONFIG.render_layout);
    expect(allowedLayout('auto', false, true)).toBe('auto');
    expect(allowedLayout('guided_zoom', false, true)).toBe(DEFAULT_CONFIG.render_layout);
    expect(allowedLayout('versus', false, false)).toBe('versus');
    expect(DEFAULT_CONFIG.render_layout).not.toBe('auto');
  });

  it('«Automático (IA)» siempre sigue caras y no tiene cámara manual', () => {
    expect(followsFaces(config({ render_layout: 'auto', use_facetracking: false }))).toBe(true);
    expect(buildCreateBody(file, config({ render_layout: 'auto', use_facetracking: false })).use_facetracking).toBe(true);
    expect(manualCameraActive(config({ render_layout: 'auto', manual_camera: true, manual_camera_zoom: 1.2 }))).toBe(false);
  });
});

describe('Zoom guiado (IA)', () => {
  it('se ofrece al final de los layouts solo si el backend lo tiene habilitado', () => {
    expect(availableLayouts(false)).not.toContain('guided_zoom');
    expect(availableLayouts(false)).toHaveLength(11);
    expect(availableLayouts(true).at(-1)).toBe('guided_zoom');
    expect(availableLayouts(true).slice(0, -1)).toEqual(availableLayouts(false));
  });

  it('nunca es el layout por defecto ni el de un punto de partida', () => {
    expect(DEFAULT_CONFIG.render_layout).toBe('fill');
    expect(PRESETS.map((preset) => preset.values.render_layout)).not.toContain('guided_zoom');
  });

  it('apagado, un proyecto copiado que lo tenía vuelve al layout por defecto', () => {
    expect(allowedLayout('guided_zoom', false)).toBe('fill');
    expect(allowedLayout('guided_zoom', true)).toBe('guided_zoom');
    expect(allowedLayout('blurred', false)).toBe('blurred');
  });

  it('una configuración guardada en el navegador no lo trae de vuelta', () => {
    expect(sanitizeConfig({ ...DEFAULT_CONFIG, render_layout: 'guided_zoom' })?.render_layout).toBe('fill');
    expect(sanitizeConfig({ ...DEFAULT_CONFIG, render_layout: 'blurred' })?.render_layout).toBe('blurred');
  });

  it('viaja como cualquier layout, sin opciones propias', () => {
    const body = buildCreateBody(file, config({ render_layout: 'guided_zoom' }));
    expect(body.render_layout).toBe('guided_zoom');
    expect(body).not.toHaveProperty('trending_color');
    expect(body).not.toHaveProperty('pip_corner');
    expect(body).not.toHaveProperty('manual_camera_x');
  });
});
