import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { Clip, ClipRubric } from '@/api/contracts/projects';
import { initialDraft, type DraftClip } from '../lib/draft';
import { ClipList } from './ClipList';

const RUBRIC: ClipRubric = {
  version: 1,
  total: 13,
  max: 15,
  criteria: {
    hook: { score: 3, reason: 'Abre con una pregunta directa.' },
    context: { score: 3, reason: 'Se entiende sin ver el resto.' },
    payoff: { score: 3, reason: 'Termina con la conclusión.' },
    emotion: { score: 2, reason: 'Tiene humor.' },
    shareability: { score: 2, reason: '' },
  },
  topic: 'precios',
};

const draft = (patch: Partial<DraftClip> = {}): DraftClip => ({
  key: 'c1',
  clipId: 'c1',
  n: 1,
  title: 'Cómo poner precios',
  start: 10,
  end: 82,
  score: 87,
  reasoning: 'Gancho fuerte · Idea completa. Arranca con una pregunta.',
  rubric: null,
  included: true,
  original: null,
  ...patch,
});

const noop = () => undefined;
const list = (clips: DraftClip[], mobile = false) =>
  render(<ClipList clips={clips} selectedKey="c1" canEdit onSelect={noop} onToggle={noop} onRemove={noop} mobile={mobile} />);

describe('D2 · rúbrica de la selección en «Por qué»', () => {
  it('sin rúbrica (lo de siempre): «Por qué» muestra solo el motivo', async () => {
    const user = userEvent.setup();
    list([draft()]);
    await user.click(screen.getByRole('button', { name: /Por qué/ }));
    expect(screen.getByText('Arranca con una pregunta.')).toBeInTheDocument();
    expect(screen.queryByText('Puntaje por criterio')).not.toBeInTheDocument();
  });

  it('con rúbrica: cada criterio con su puntaje de 0 a 3, su motivo y el total', async () => {
    const user = userEvent.setup();
    list([draft({ rubric: RUBRIC })]);
    expect(screen.queryByText('Puntaje por criterio')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Por qué/ }));

    expect(screen.getByText('Puntaje por criterio')).toBeInTheDocument();
    expect(screen.getByLabelText('13 de 15 puntos')).toHaveTextContent('13 / 15');
    const rubric = screen.getByText('Puntaje por criterio').closest('div') as HTMLElement;
    const rows = within(rubric).getAllByRole('listitem');
    expect(rows.map((row) => row.textContent)).toEqual([
      'Gancho3/3Abre con una pregunta directa.',
      'Se entiende solo3/3Se entiende sin ver el resto.',
      'Cierre3/3Termina con la conclusión.',
      'Emoción o novedad2/3Tiene humor.',
      'Para compartir2/3',
    ]);
    // The reasoning of before is still there.
    expect(screen.getByText('Arranca con una pregunta.')).toBeInTheDocument();
  });

  it('con rúbrica y sin motivo escrito, «Por qué» igual se puede abrir', async () => {
    const user = userEvent.setup();
    list([draft({ reasoning: '', rubric: RUBRIC })]);
    await user.click(screen.getByRole('button', { name: /Por qué/ }));
    expect(screen.getByText('Gancho')).toBeInTheDocument();
  });

  it('si la selección movió el inicio al gancho, lo dice con el inicio de antes; si no, no dice nada', async () => {
    const user = userEvent.setup();
    const moved: ClipRubric = { ...RUBRIC, hook_moved_from: 112.4, hook_before: { score: 1, reason: 'Empieza en medio de una frase.' } };
    const { unmount } = list([draft({ rubric: moved })]);
    await user.click(screen.getByRole('button', { name: /Por qué/ }));
    expect(screen.getByText('Inicio movido al gancho (antes 01:52)')).toBeInTheDocument();
    // The hook shown is the one of the clip as it starts now, never the one it had.
    expect(screen.getByText('Abre con una pregunta directa.')).toBeInTheDocument();
    expect(screen.queryByText('Empieza en medio de una frase.')).not.toBeInTheDocument();
    unmount();

    list([draft({ rubric: RUBRIC })]);
    await user.click(screen.getByRole('button', { name: /Por qué/ }));
    expect(screen.getByText('Puntaje por criterio')).toBeInTheDocument();
    expect(screen.queryByText(/Inicio movido/)).not.toBeInTheDocument();
  });

  it('un inicio movido desde el segundo 0 también se dice', async () => {
    const user = userEvent.setup();
    list([draft({ rubric: { ...RUBRIC, hook_moved_from: 0 } })]);
    await user.click(screen.getByRole('button', { name: /Por qué/ }));
    expect(screen.getByText('Inicio movido al gancho (antes 00:00)')).toBeInTheDocument();
  });

  it('en el teléfono se ve en el detalle del clip elegido', () => {
    list([draft({ rubric: RUBRIC })], true);
    expect(screen.getByText('Puntaje por criterio')).toBeInTheDocument();
    expect(screen.getByText('Termina con la conclusión.')).toBeInTheDocument();
  });

  it('la revisión toma la rúbrica del clip sugerido; un clip sin ella queda como antes', () => {
    const clip = (id: string, extra: Partial<Clip> = {}): Clip =>
      ({
        id,
        project: 'p',
        title: id,
        s3_object_key: null,
        start_time: 0,
        end_time: 30,
        virality_score: 80,
        ai_reasoning: '',
        status: 'draft',
        created_at: '2026-11-29T12:00:00Z',
        layers: [],
        ...extra,
      }) as Clip;
    const { clips } = initialDraft([clip('a', { selection_rubric: RUBRIC }), clip('b', { selection_rubric: null }), clip('c')]);
    expect(clips.map((item) => item.rubric?.total ?? null)).toEqual([13, null, null]);
  });

  it('una rúbrica con una forma que el contrato no conoce se lee como «sin rúbrica», y el clip no se pierde', () => {
    const body = {
      id: '0b6f0d3e-6f0a-4f0e-9d51-2f1f3b0c9a11',
      project: '0b6f0d3e-6f0a-4f0e-9d51-2f1f3b0c9a12',
      title: 'Clip',
      s3_object_key: null,
      start_time: 0,
      end_time: 30,
      virality_score: 80,
      ai_reasoning: '',
      status: 'draft',
      created_at: '2026-11-29T12:00:00Z',
      layers: [],
    };
    for (const future of [{ version: 2, puntos: [3, 2] }, 'texto', 42, { ...RUBRIC, criteria: { hook: { score: 9, reason: '' } } }]) {
      const parsed = Clip.safeParse({ ...body, selection_rubric: future });
      expect(parsed.success).toBe(true);
      expect(parsed.success && parsed.data.selection_rubric).toBeNull();
    }
    expect(Clip.parse({ ...body, selection_rubric: RUBRIC }).selection_rubric?.total).toBe(13);
    expect(Clip.parse({ ...body, selection_rubric: null }).selection_rubric).toBeNull();
    expect(Clip.safeParse(body).success).toBe(true);
    // The rest of the clip is still checked: only the rubric degrades.
    expect(Clip.safeParse({ ...body, start_time: 'cero', selection_rubric: RUBRIC }).success).toBe(false);
  });

  it('el contrato acepta la rúbrica del backend y rechaza un puntaje fuera de 0–3', () => {
    expect(ClipRubric.safeParse(RUBRIC).success).toBe(true);
    expect(ClipRubric.safeParse({ ...RUBRIC, criteria: { ...RUBRIC.criteria, hook: { score: 4, reason: '' } } }).success).toBe(false);
    // The rubric's hook (AI_SELECTION_HOOK_ENABLED): where the clip started before and the hook it had there.
    const moved = ClipRubric.parse({ ...RUBRIC, hook_moved_from: 112.4, hook_before: { score: 1, reason: 'Flojo.' } });
    expect(moved.hook_moved_from).toBe(112.4);
    expect(moved.hook_before).toEqual({ score: 1, reason: 'Flojo.' });
    expect(ClipRubric.parse(RUBRIC).hook_moved_from).toBeUndefined();
    expect(ClipRubric.safeParse({ ...RUBRIC, hook_moved_from: -1 }).success).toBe(false);
  });
});
