import { configure, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type { MockDb, MockProject } from '@/api/mocks/db';
import { server } from '@/api/mocks/server';
import { loadDb, saveDb } from '@/api/mocks/state';
import { ClipsScreen } from './ClipsScreen';
import { ProjectShell } from './ProjectShell';
import { stopRenderBlocked, stopRenderSummary } from './StopRenderDialog';
import { projectId, renderScreen, signIn } from './test-utils';

const nav = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), pathname: '/proyectos' }));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: nav.push, replace: nav.replace, back: vi.fn(), refresh: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => nav.pathname,
  useSearchParams: () => new URLSearchParams(),
  useParams: () => ({}),
}));

configure({ asyncUtilTimeout: 8000 });
vi.setConfig({ testTimeout: 30_000 });

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
  vi.clearAllMocks();
});
afterAll(() => server.close());

const TITLE = 'Charla en la UTN';
const STOP_PATH = /\/api\/v1\/projects\/[0-9a-f-]{36}\/render\/stop\/$/;

/**
 * The seeded project in the middle of a paid render of its six clips (five delivered, the last one
 * failed), `queued` of them (the first n, or the ones at those indexes) still in the queue and the rest
 * taken by a worker. The simulated worker claims nothing else meanwhile.
 */
function rendering(queued: number | number[], user: Parameters<typeof signIn>[1] = 'lucia') {
  const inQueue = (index: number) => (typeof queued === 'number' ? index < queued : queued.includes(index));
  signIn('estudio-norte', user);
  const db: MockDb = loadDb();
  const project = db.projects.find((item) => item.title.startsWith(TITLE)) as MockProject;
  const wallet = db.wallets.find((item) => item.workspace === project.workspace);
  if (!wallet) throw new Error('falta la billetera');
  const amount = 12;
  const reservation = {
    ...(db.transactions.find((item) => item.workspace === project.workspace) as MockDb['transactions'][number]),
    id: '00000009-0000-4000-8000-00000000d001',
    amount,
    reserved_amount: amount,
    status: 'RESERVED' as const,
    kind: 'reserved' as const,
    category: 'render' as const,
    description: `Render con otro estilo: ${project.title}`,
    settled_at: null,
    project: { id: project.id, title: project.title },
  };
  db.transactions.unshift(reservation);
  wallet.available_balance -= amount;
  wallet.reserved_balance += amount;
  const previous: NonNullable<MockProject['_paidRender']>['previous'] = {};
  project.clips.forEach((clip, index) => {
    if (clip.status === 'completed' && clip.s3_object_key) previous[clip.id] = { status: 'completed', key: clip.s3_object_key };
    if (inQueue(index)) {
      clip.status = 'draft';
      clip.render_queued = true;
    } else {
      clip.status = 'rendering';
      delete clip.render_queued;
    }
  });
  project.status = 'rendering';
  project.pipeline_stage = 'render_dispatched';
  project._reservations.push(reservation.id);
  project._paidRender = { reservation: reservation.id, clipIds: project.clips.map((clip) => clip.id), scope: 'project', previous };
  project._sim = { phase: 'render', startedAt: Date.now() + 3_600_000 };
  saveDb(db);
  const id = projectId(TITLE);
  nav.pathname = `/proyectos/${id}/clips`;
  renderScreen(
    <ProjectShell projectId={id}>
      <ClipsScreen projectId={id} />
    </ProjectShell>,
  );
  return { id, user: userEvent.setup(), available: wallet.available_balance };
}

function stopRequests() {
  const seen: string[] = [];
  server.events.on('request:start', ({ request }) => {
    if (request.method === 'POST' && STOP_PATH.test(new URL(request.url).pathname)) seen.push(request.url);
  });
  return seen;
}

describe('Detener render', () => {
  it('mientras renderiza hay un «Detener render» que explica qué pasa con los tokens antes de pedir nada', async () => {
    const requests = stopRequests();
    const { user } = rendering(6);

    await user.click(await screen.findByRole('button', { name: 'Detener render' }));

    const dialog = await screen.findByRole('alertdialog', { name: '¿Detener el render?' });
    expect(within(dialog).getByText('Los clips que todavía no empezaron a renderizarse se detienen y te devolvemos sus tokens.')).toBeInTheDocument();
    expect(within(dialog).getByText('Los que ya se están renderizando terminan y se cobran.')).toBeInTheDocument();
    expect(within(dialog).getByText('Ahora: 6 clips en cola y 0 renderizándose.')).toBeInTheDocument();
    expect(requests).toEqual([]);

    // «Seguir renderizando» closes it and nothing is asked.
    await user.click(within(dialog).getByRole('button', { name: 'Seguir renderizando' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    expect(requests).toEqual([]);
    expect(loadDb().projects.find((item) => item.title.startsWith(TITLE))?.status).toBe('rendering');
  });

  it('confirmar lo pide una vez, dice cuántos clips quedaron sin renderizar y cuánto volvió, y la pantalla deja de renderizar', async () => {
    const requests = stopRequests();
    const { user, available } = rendering(6);

    await user.click(await screen.findByRole('button', { name: 'Detener render' }));
    const dialog = await screen.findByRole('alertdialog', { name: '¿Detener el render?' });
    await user.click(within(dialog).getByRole('button', { name: 'Detener render' }));

    expect(await screen.findByText('Detuviste el render: 6 clips sin renderizar. Te devolvimos 12 tokens.')).toBeInTheDocument();
    expect(requests).toHaveLength(1);
    // The screen follows: the project is no longer rendering and the button is gone.
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Detener render' })).toBeNull());
    expect(screen.queryByRole('alertdialog')).toBeNull();
    const db = loadDb();
    const project = db.projects.find((item) => item.title.startsWith(TITLE));
    expect(project?.status).toBe('partial');
    expect(db.wallets.find((item) => item.workspace === project?.workspace)?.available_balance).toBeCloseTo(available + 12, 2);
  });

  it('con clips ya renderizándose avisa que esos terminan y se cobran, y el proyecto sigue renderizando', async () => {
    const { user } = rendering(2);

    await user.click(await screen.findByRole('button', { name: 'Detener render' }));
    const dialog = await screen.findByRole('alertdialog', { name: '¿Detener el render?' });
    expect(within(dialog).getByText('Ahora: 2 clips en cola y 4 renderizándose.')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Detener render' }));

    expect(
      await screen.findByText(/^Detuviste el render: 2 clips sin renderizar\. Los 4 clips que ya se estaban renderizando terminan y se cobran\. Cuando termine te devolvemos unos [\d.,]+ tokens\.$/),
    ).toBeInTheDocument();
    expect(loadDb().projects.find((item) => item.title.startsWith(TITLE))?.status).toBe('rendering');
    // Still rendering, with nothing left in the queue: the button says why it can do nothing now.
    await waitFor(() => expect(screen.getByRole('button', { name: 'Detener render' })).toHaveAttribute('aria-disabled', 'true'));
  });

  it('con todos los clips ya renderizándose el botón está deshabilitado y no abre nada', async () => {
    const requests = stopRequests();
    const { user } = rendering(0);
    const button = await screen.findByRole('button', { name: 'Detener render' });
    expect(button).toHaveAttribute('aria-disabled', 'true');
    await user.click(button);
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(requests).toEqual([]);
  });

  it('mientras terminan los clips que seguían, «Reintentar» del clip detenido está deshabilitado', async () => {
    const requests: string[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'POST' && /\/retry\/$/.test(new URL(request.url).pathname)) requests.push(request.url);
    });
    // In the queue: a clip that had a file and the one that never rendered.
    const { user } = rendering([0, 5]);
    await user.click(await screen.findByRole('button', { name: 'Detener render' }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Detener render' }));
    expect(await screen.findByText(/^Detuviste el render: 2 clips sin renderizar\./)).toBeInTheDocument();

    const retry = (await screen.findAllByRole('button', { name: 'Reintentar' }))[0] as HTMLElement;
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    await user.click(retry);
    expect(requests).toEqual([]);
    const project = loadDb().projects.find((item) => item.title.startsWith(TITLE));
    // The one that had a file is back to it at once; the other stays in error until the render ends.
    expect([project?.status, project?.clips[0]?.status, project?.clips[5]?.status]).toEqual(['rendering', 'completed', 'failed']);
  });

  it('si el render ya había terminado, lo dice y no muestra un error', async () => {
    const { user } = rendering(6);
    await user.click(await screen.findByRole('button', { name: 'Detener render' }));
    const dialog = await screen.findByRole('alertdialog', { name: '¿Detener el render?' });
    // It ended while the dialog was open.
    const db = loadDb();
    const project = db.projects.find((item) => item.title.startsWith(TITLE)) as MockProject;
    project.status = 'completed';
    saveDb(db);

    await user.click(within(dialog).getByRole('button', { name: 'Detener render' }));

    expect(await screen.findByText('El render ya había terminado.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  });

  it('un proyecto que no renderiza no lo muestra, y un lector lo ve deshabilitado', async () => {
    signIn('estudio-norte');
    const id = projectId(TITLE);
    nav.pathname = `/proyectos/${id}/clips`;
    const first = renderScreen(
      <ProjectShell projectId={id}>
        <ClipsScreen projectId={id} />
      </ProjectShell>,
    );
    expect(await screen.findByRole('heading', { name: /Charla en la UTN/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Detener render' })).toBeNull();
    first.unmount();

    const viewer = loadDb().members.find((member) => member.role === 'viewer' && member.status === 'active');
    if (!viewer) throw new Error('falta un lector');
    const lector = Object.entries((await import('@/api/mocks/seed')).USER_IDS).find(([, userId]) => userId === viewer.user)?.[0];
    if (!lector) throw new Error('el lector no es uno de los usuarios con nombre');
    rendering(6, lector as Parameters<typeof signIn>[1]);
    const button = await screen.findByRole('button', { name: 'Detener render' });
    expect(button).toHaveAttribute('aria-disabled', 'true');
    await userEvent.setup().click(button);
    expect(screen.queryByRole('alertdialog')).toBeNull();
  });
});

describe('Detener render · video completo', () => {
  const WHOLE = 'Tutorial de Notion';

  /** The whole video in a render: its first one (paid by its creation) or one asked for later, queued or taken. */
  function wholeVideo(kind: 'first' | 'again', clipStatus: 'draft' | 'rendering') {
    signIn('estudio-norte');
    const db: MockDb = loadDb();
    const project = db.projects.find((item) => item.title.startsWith(WHOLE)) as MockProject;
    const clip = project.clips[0];
    if (!clip) throw new Error('falta el clip del video');
    const wallet = db.wallets.find((item) => item.workspace === project.workspace);
    if (!wallet) throw new Error('falta la billetera');
    const previous = { [clip.id]: { status: 'completed' as const, key: clip.s3_object_key ?? null } };
    project.status = 'rendering';
    project.pipeline_stage = 'render_dispatched';
    project._sim = { phase: 'render', startedAt: Date.now() + 3_600_000 };
    clip.status = clipStatus;
    if (kind === 'first') {
      if (project.cost) project.cost = { ...project.cost, state: 'reserved' };
      clip.s3_object_key = null;
    } else {
      const reservation = {
        ...(db.transactions.find((item) => item.workspace === project.workspace) as MockDb['transactions'][number]),
        id: '00000009-0000-4000-8000-00000000d002',
        amount: 30,
        reserved_amount: 30,
        status: 'RESERVED' as const,
        kind: 'reserved' as const,
        category: 'render' as const,
        description: `Render con otro estilo: ${project.title}`,
        settled_at: null,
        project: { id: project.id, title: project.title },
      };
      db.transactions.unshift(reservation);
      wallet.available_balance -= 30;
      wallet.reserved_balance += 30;
      project._reservations.push(reservation.id);
      project._paidRender = { reservation: reservation.id, clipIds: [clip.id], scope: 'project', previous };
      if (clipStatus === 'draft') clip.render_queued = true;
    }
    saveDb(db);
    const id = projectId(WHOLE);
    nav.pathname = `/proyectos/${id}/resultado`;
    renderScreen(
      <ProjectShell projectId={id}>
        <div />
      </ProjectShell>,
    );
    return { user: userEvent.setup(), key: previous[clip.id]?.key };
  }

  it('el primer render no se puede detener: el botón está deshabilitado y no pide nada', async () => {
    const requests = stopRequests();
    const { user } = wholeVideo('first', 'rendering');
    const button = await screen.findByRole('button', { name: 'Detener render' });
    expect(button).toHaveAttribute('aria-disabled', 'true');
    await user.click(button);
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(requests).toEqual([]);
  });

  it('uno que se renderiza de nuevo y sigue en cola se detiene, con textos del video', async () => {
    const { user, key } = wholeVideo('again', 'draft');
    await user.click(await screen.findByRole('button', { name: 'Detener render' }));
    const dialog = await screen.findByRole('alertdialog', { name: '¿Detener el render?' });
    expect(within(dialog).getByText('El video todavía no empezó a renderizarse: se detiene y te devolvemos los tokens de este render.')).toBeInTheDocument();
    expect(within(dialog).getByText('Si ya tenías un video renderizado, queda ese. Si justo empezó a renderizarse, termina y se cobra.')).toBeInTheDocument();
    expect(within(dialog).queryByText(/clips/)).toBeNull();

    await user.click(within(dialog).getByRole('button', { name: 'Detener render' }));

    expect(await screen.findByText('Detuviste el render del video. Te devolvimos 30 tokens.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Detener render' })).toBeNull());
    const project = loadDb().projects.find((item) => item.title.startsWith(WHOLE));
    expect([project?.status, project?.clips[0]?.status, project?.clips[0]?.s3_object_key]).toEqual(['completed', 'completed', key]);
  });

  it('uno que se renderiza de nuevo y ya empezó: el botón está deshabilitado', async () => {
    wholeVideo('again', 'rendering');
    expect(await screen.findByRole('button', { name: 'Detener render' })).toHaveAttribute('aria-disabled', 'true');
  });
});

describe('stopRenderBlocked', () => {
  const clip = (status: string, queued = false) => ({ status, render_queued: queued }) as never;
  const whole = { project_type: 'single_edit' as const, metadata: { priced_duration_s: 30 } as never };
  const clips = { project_type: 'repurpose' as const, metadata: {} as never };

  it('dice por qué no hay nada que detener, o null si lo hay', () => {
    expect(stopRenderBlocked({ ...clips, clips: [clip('draft', true), clip('rendering')], cost: null })).toBeNull();
    expect(stopRenderBlocked({ ...clips, clips: [clip('rendering')], cost: null })).toBe('Los clips ya se están renderizando: terminan y se cobran');
    expect(stopRenderBlocked({ ...whole, clips: [clip('draft', true)], cost: { amount: 15, state: 'reserved', transaction_id: 'x' } as never })).toMatch(/^El primer render del video completo no se puede detener/);
    expect(stopRenderBlocked({ ...whole, clips: [clip('draft', true)], cost: { amount: 15, state: 'charged', transaction_id: 'x' } as never })).toBeNull();
    expect(stopRenderBlocked({ ...whole, clips: [clip('rendering')], cost: { amount: 15, state: 'charged', transaction_id: 'x' } as never })).toBe('El video ya se está renderizando: termina y se cobra');
  });
});

describe('stopRenderSummary', () => {
  it('en un video completo habla del video', () => {
    expect(stopRenderSummary({ stopped: 1, finishing: 0, refunded: 30, refund_pending: 0 }, true)).toBe('Detuviste el render del video. Te devolvimos 30 tokens.');
    expect(stopRenderSummary({ stopped: 0, finishing: 1, refunded: 0, refund_pending: 0 }, true)).toBe('El video ya se estaba renderizando: termina y se cobra.');
  });

  it('dice qué se detuvo, qué termina y qué pasa con los tokens', () => {
    expect(stopRenderSummary({ stopped: 1, finishing: 0, refunded: 5, refund_pending: 0 })).toBe('Detuviste el render: 1 clip sin renderizar. Te devolvimos 5 tokens.');
    expect(stopRenderSummary({ stopped: 3, finishing: 1, refunded: 0, refund_pending: 15 })).toBe(
      'Detuviste el render: 3 clips sin renderizar. El clip que ya se estaba renderizando termina y se cobra. Cuando termine te devolvemos unos 15 tokens.',
    );
    expect(stopRenderSummary({ stopped: 0, finishing: 2, refunded: 0, refund_pending: 0 })).toBe(
      'No había clips en cola para detener. Los 2 clips que ya se estaban renderizando terminan y se cobran.',
    );
    expect(stopRenderSummary({ stopped: 0, finishing: 0, refunded: 0, refund_pending: 0 })).toBe('No había clips en cola para detener.');
  });
});
