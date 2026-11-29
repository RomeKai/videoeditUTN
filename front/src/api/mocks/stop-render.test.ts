// @vitest-environment node
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { apiCall } from '../client';
import * as billing from '../contracts/billing';
import * as clips from '../contracts/clips';
import * as notifications from '../contracts/notifications';
import * as projects from '../contracts/projects';
import { ApiError } from '../errors';
import { setActiveWorkspaceId, setTokens } from '../session';
import { USER_IDS, WORKSPACE_IDS } from './seed';
import { server } from './server';
import { SIM, tick } from './sim';
import { applyScenario, loadDb, mockTokens, saveDb } from './state';

/**
 * «Detener render» in the mocks, with the rules of the backend (views_clips.py · ProjectRenderStopView):
 * the clips still in the queue leave the render and are never charged, the ones a worker took finish
 * and are charged, and the one reservation of the render is settled once.
 */

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

function signIn(user: keyof typeof USER_IDS = 'lucia') {
  setTokens(mockTokens(USER_IDS[user]));
  setActiveWorkspaceId(WORKSPACE_IDS.estudio);
}

function advance(ms: number) {
  const db = loadDb();
  for (const project of db.projects) if (project._sim) project._sim.startedAt -= ms;
  tick(db, Date.now());
  saveDb(db);
}

const TITLE = 'Charla en la UTN';
const seeded = () => {
  const project = loadDb().projects.find((item) => item.title.startsWith(TITLE));
  if (!project) throw new Error(`No hay proyecto «${TITLE}»`);
  return project;
};
const transaction = (id: string) => loadDb().transactions.find((item) => item.id === id);
const stop = (id: string) => apiCall(projects.stopProjectRender, { params: { id } });
const activity = async (id: string) => (await apiCall(projects.getProjectActivity, { params: { id } })).filter((item) => item.type === 'render_finished');
const bell = async (id: string) => (await apiCall(notifications.listNotifications)).results.filter((item) => item.project_id === id && item.type === 'render_finished');

/** «Renderizar todo de nuevo» of the six clips (five delivered, one failed): all in the queue. */
async function rerender() {
  const db = loadDb();
  const project = db.projects.find((item) => item.title.startsWith(TITLE));
  if (!project) throw new Error('falta el proyecto');
  db.posts = db.posts.filter((post) => post.clip.project_id !== project.id);
  saveDb(db);
  const paid = await apiCall(projects.rerenderProject, { params: { id: project.id }, body: { editing_style: 'hormozi' } });
  return { project, paid };
}

describe('mocks · detener render (ProjectRenderStopView)', () => {
  beforeEach(() => {
    applyScenario('estudio-norte');
    signIn();
  });

  it('con todo en cola: nada se renderiza, la reserva vuelve entera y no avisa que terminó', async () => {
    const before = await apiCall(billing.getWallet);
    const told = (await bell(seeded().id)).length;
    const { project, paid } = await rerender();

    const result = await stop(project.id);

    expect(result).toMatchObject({ stopped: 6, finishing: 0, refunded: paid.final_cost, refund_pending: 0, message: 'Render detenido.' });
    expect(transaction(paid.transaction_id)).toMatchObject({ status: 'FAILED' });
    const wallet = await apiCall(billing.getWallet);
    expect([wallet.available_balance, wallet.reserved_balance]).toEqual([before.available_balance, before.reserved_balance]);
    const after = await apiCall(projects.getProject, { params: { id: project.id } });
    // The five that had a file keep it; the one that never rendered stays in error, to render later.
    expect(after.status).toBe('partial');
    expect(after.clips.map((clip) => clip.status).sort()).toEqual(['completed', 'completed', 'completed', 'completed', 'completed', 'failed']);
    expect(after.clips.some((clip) => clip.render_queued)).toBe(false);
    const [line] = await activity(project.id);
    expect(line?.description).toMatch(/^Render detenido: 6 clips sin renderizar\. Te devolvimos [\d.,]+ tokens?\.$/);
    expect(line?.actor?.id).toBe(USER_IDS.lucia);
    expect((await bell(project.id)).length).toBe(told);
    // Later ticks render nothing of what was stopped.
    advance(SIM.clipMs * 10);
    expect(transaction(paid.transaction_id)).toMatchObject({ status: 'FAILED' });
    expect((await apiCall(billing.getWallet)).available_balance).toBe(before.available_balance);
  });

  it('un segundo pedido después de detenerlo todo es un 409 not_rendering y no mueve tokens', async () => {
    const { project } = await rerender();
    await stop(project.id);
    const wallet = await apiCall(billing.getWallet);

    const again = await stop(project.id).catch((error: unknown) => error);

    expect(again).toBeInstanceOf(ApiError);
    expect([(again as ApiError).status, (again as ApiError).code]).toEqual([409, 'not_rendering']);
    expect(await apiCall(billing.getWallet)).toMatchObject({ available_balance: wallet.available_balance, reserved_balance: wallet.reserved_balance });
  });

  it('los clips que ya tomó un worker no se detienen: terminan y se cobran', async () => {
    const before = await apiCall(billing.getWallet);
    const { project, paid } = await rerender();
    advance(SIM.claimMs); // a worker took them all

    const result = await stop(project.id);

    expect(result).toMatchObject({ stopped: 0, finishing: 6, refunded: 0, refund_pending: 0, project_status: 'rendering' });
    expect(transaction(paid.transaction_id)).toMatchObject({ status: 'RESERVED' });
    advance(SIM.clipMs * 10);
    expect(transaction(paid.transaction_id)).toMatchObject({ status: 'COMPLETED', amount: paid.final_cost });
    expect((await apiCall(billing.getWallet)).available_balance).toBeCloseTo(before.available_balance - paid.final_cost, 2);
    expect((await activity(project.id))[0]?.description).not.toMatch(/detenido/);
  });

  it('con clips en cola y otros renderizándose: los primeros vuelven al terminar los segundos, una sola vez', async () => {
    const before = await apiCall(billing.getWallet);
    const { project, paid } = await rerender();
    // A worker took three of the six; the others still wait.
    const db = loadDb();
    const mine = db.projects.find((item) => item.id === project.id);
    if (!mine?._sim) throw new Error('el render no empezó');
    mine._sim.startedAt = Date.now() + 600_000; // nobody else is claimed meanwhile
    const taken = mine.clips.slice(0, 3);
    for (const clip of taken) {
      clip.status = 'rendering';
      delete clip.render_queued;
    }
    saveDb(db);
    const seconds = (list: Array<{ start_time: number; end_time: number }>) => list.reduce((sum, clip) => sum + (clip.end_time - clip.start_time), 0);
    const share = seconds(taken) / seconds(mine.clips);

    const result = await stop(project.id);

    expect(result).toMatchObject({ stopped: 3, finishing: 3, refunded: 0, project_status: 'rendering' });
    // As the backend, right after the stop: the stopped clips that had a file are back to it; the one that never rendered is in error.
    const midway = await apiCall(projects.getProject, { params: { id: project.id } });
    expect(midway.clips.map((clip) => clip.status)).toEqual(['rendering', 'rendering', 'rendering', 'completed', 'completed', 'failed']);
    expect(midway.clips.slice(3, 5).map((clip) => clip.s3_object_key)).toEqual(project.clips.slice(3, 5).map((clip) => clip.s3_object_key));
    expect(result.refund_pending).toBeCloseTo(paid.final_cost * (1 - share), 1);
    expect(transaction(paid.transaction_id)).toMatchObject({ status: 'RESERVED' });
    expect(await stop(project.id)).toMatchObject({ stopped: 0, finishing: 3, refunded: 0, refund_pending: 0 });

    const running = loadDb();
    const sim = running.projects.find((item) => item.id === project.id)?._sim;
    if (sim) sim.startedAt = Date.now() - SIM.claimMs - SIM.clipMs * 10;
    tick(running, Date.now());
    saveDb(running);

    const charged = Math.round(paid.final_cost * share * 100) / 100;
    expect(transaction(paid.transaction_id)).toMatchObject({ status: 'COMPLETED', amount: charged });
    expect((await apiCall(billing.getWallet)).available_balance).toBeCloseTo(before.available_balance - charged, 2);
    const [line] = await activity(project.id);
    expect(line?.description).toMatch(/^Render detenido: 3 clips sin renderizar y 3 clips listos\. Te devolvimos [\d.,]+ tokens?\.$/);
    const [notice] = await bell(project.id);
    expect(notice?.body).toBe(line?.description);
  });

  it('el reintento de un clip detenido en cola devuelve su reserva y el clip sigue en error', async () => {
    const project = seeded();
    const failed = project.clips.find((clip) => clip.status === 'failed');
    if (!failed) throw new Error('falta el clip fallido');
    const before = await apiCall(billing.getWallet);
    const retried = await apiCall(clips.retryClip, { params: { id: failed.id } });

    const result = await stop(project.id);

    expect(result).toMatchObject({ stopped: 1, finishing: 0, refunded: retried.final_cost });
    expect(transaction(retried.transaction_id)).toMatchObject({ status: 'FAILED' });
    expect((await apiCall(billing.getWallet)).available_balance).toBe(before.available_balance);
    const after = await apiCall(projects.getProject, { params: { id: project.id } });
    expect(after.clips.find((clip) => clip.id === failed.id)?.status).toBe('failed');
    expect((await activity(project.id))[0]?.description).toMatch(/^Render detenido: 1 clip sin renderizar\. Te devolvimos [\d.,]+ tokens?\.$/);
  });

  it('el primer render de un video completo no se detiene: 409 whole_video_first_render y nada cambia', async () => {
    const db = loadDb();
    const whole = db.projects.find((item) => item.title.startsWith('Tutorial de Notion'));
    if (!whole) throw new Error('falta el video completo');
    whole.status = 'rendering';
    whole.pipeline_stage = 'render_dispatched';
    for (const clip of whole.clips) clip.status = 'rendering';
    whole._sim = { phase: 'render', startedAt: Date.now() + 600_000 };
    saveDb(db);
    const before = await apiCall(billing.getWallet);

    const refused = await stop(whole.id).catch((error: unknown) => error);

    expect([(refused as ApiError).status, (refused as ApiError).code]).toEqual([409, 'whole_video_first_render']);
    expect((refused as ApiError).message).toMatch(/El primer render del video completo no se puede detener/);
    expect(await apiCall(billing.getWallet)).toMatchObject({ available_balance: before.available_balance, reserved_balance: before.reserved_balance });
    expect((await apiCall(projects.getProject, { params: { id: whole.id } })).status).toBe('rendering');
  });

  it('un video completo que se renderiza de nuevo sí se detiene: queda el video anterior y vuelve la reserva', async () => {
    const whole = loadDb().projects.find((item) => item.title.startsWith('Tutorial de Notion'));
    if (!whole) throw new Error('falta el video completo');
    const before = await apiCall(billing.getWallet);
    const paid = await apiCall(projects.rerenderProject, { params: { id: whole.id }, body: {} });

    const result = await stop(whole.id);

    expect(result).toMatchObject({ stopped: 1, finishing: 0, refunded: paid.final_cost });
    expect((await apiCall(billing.getWallet)).available_balance).toBe(before.available_balance);
    const after = await apiCall(projects.getProject, { params: { id: whole.id } });
    expect([after.status, after.clips[0]?.status, after.clips[0]?.s3_object_key]).toEqual(['completed', whole.clips[0]?.status, whole.clips[0]?.s3_object_key]);
    expect((await activity(whole.id))[0]?.description).toMatch(/^Render detenido: quedó el video anterior\. Te devolvimos [\d.,]+ tokens?\.$/);
  });

  it('un proyecto que no se está renderizando es un 409, y un lector no puede detener', async () => {
    const project = seeded();
    const idle = await stop(project.id).catch((error: unknown) => error);
    expect([(idle as ApiError).status, (idle as ApiError).code]).toEqual([409, 'not_rendering']);

    await rerender();
    const db = loadDb();
    const viewer = db.members.find((member) => member.workspace === WORKSPACE_IDS.estudio && member.role === 'viewer' && member.status === 'active');
    if (!viewer?.user) throw new Error('falta un lector');
    setTokens(mockTokens(viewer.user));
    const refused = await stop(project.id).catch((error: unknown) => error);
    expect((refused as ApiError).status).toBe(403);
    expect(seeded().status).toBe('rendering');
  });
});
