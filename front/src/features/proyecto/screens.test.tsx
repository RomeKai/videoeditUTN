import { configure, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { apiCall } from '@/api/client';
import { getProject } from '@/api/contracts/projects';
import type { MockDb, MockProject } from '@/api/mocks/db';
import { server } from '@/api/mocks/server';
import { loadDb, saveDb } from '@/api/mocks/state';
import { MOCK_SETTINGS } from '@/api/mocks/seed';
import { serializeProject } from '@/api/mocks/serialize';
import { renderStyle } from '@/api/mocks/style';
import {
  BRAND_KIT_APPLIES,
  BRAND_KIT_FREE,
  BRAND_KIT_LOGO_UNUSABLE,
  BRAND_KIT_PENDING,
  BRAND_KIT_RERENDER_NOTE,
  BRAND_KIT_RERENDER_NOTE_PARTIAL,
  BRAND_KIT_WAITS_RENDER,
  RERENDER_APPLIES_SAVED,
} from '@/lib/brand-kit';
import { formatTime } from '@/lib/format';
import { ActivityScreen } from './ActivityScreen';
import { ClipsScreen } from './ClipsScreen';
import { ProjectShell } from './ProjectShell';
import { RerenderDialog, rerenderClipsOf, rerenderLayouts, rerenderPostsBlock, rerenderSeconds } from './RerenderDialog';
import { ResultScreen } from './ResultScreen';
import { SummaryScreen } from './SummaryScreen';
import { projectId, renderScreen, signIn } from './test-utils';
import { TranscriptScreen } from './TranscriptScreen';

const nav = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), pathname: '/proyectos' }));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: nav.push, replace: nav.replace, back: vi.fn(), refresh: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => nav.pathname,
  useSearchParams: () => new URLSearchParams(),
  useParams: () => ({}),
}));
// jsdom cannot follow a download link; the screens only need to hand it the URL.
const downloads = vi.hoisted(() => ({ url: vi.fn(), text: vi.fn() }));
vi.mock('@/lib/download', async (original) => ({ ...(await original<typeof import('@/lib/download')>()), downloadUrl: downloads.url, downloadText: downloads.text }));

// These tests go through the whole screen and the mocked API. On a busy machine (several suites at once)
// the defaults of 1 s per query and 5 s per test are too tight; nothing here waits that long otherwise.
configure({ asyncUtilTimeout: 8000 });
vi.setConfig({ testTimeout: 30_000 });

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
  vi.clearAllMocks();
  MOCK_SETTINGS.guidedZoomEnabled = false;
});
afterAll(() => server.close());

type Tab = '' | 'clips' | 'resultado' | 'transcripcion' | 'actividad';

/** Changes the seeded project before the screen loads it (states the scenarios do not have). */
function change(title: string, edit: (project: MockProject, db: MockDb) => void) {
  const db = loadDb();
  const project = db.projects.find((item) => item.title.startsWith(title));
  if (!project) throw new Error(`No hay proyecto «${title}»`);
  edit(project, db);
  saveDb(db);
}

/** The mock finishes renders after a few seconds; this makes them due now, so only the screen's own polling is left to wait for. */
function finishRenders() {
  const db = loadDb();
  for (const project of db.projects) {
    if (project._sim) project._sim.startedAt -= 600_000;
  }
  saveDb(db);
}

function open(title: string, tab: Tab, scenario = 'todos-los-estados', user: Parameters<typeof signIn>[1] = 'lucia', edit?: (project: MockProject, db: MockDb) => void) {
  signIn(scenario, user);
  if (edit) change(title, edit);
  const id = projectId(title);
  nav.pathname = `/proyectos/${id}${tab ? `/${tab}` : ''}`;
  const content =
    tab === 'clips' ? <ClipsScreen projectId={id} /> : tab === 'resultado' ? <ResultScreen projectId={id} /> : tab === 'transcripcion' ? <TranscriptScreen projectId={id} /> : tab === 'actividad' ? <ActivityScreen projectId={id} /> : <SummaryScreen />;
  renderScreen(<ProjectShell projectId={id}>{content}</ProjectShell>);
  return { id, user: userEvent.setup() };
}

describe('D1 · Proyecto', () => {
  it('procesando: cabecera, pasos y pestañas que todavía no se pueden abrir', async () => {
    open('Clase 3', '');
    expect(await screen.findByRole('heading', { level: 1, name: 'Clase 3: Finanzas personales' })).toBeInTheDocument();
    expect(screen.getAllByText('Transcribiendo').length).toBeGreaterThan(0);
    expect(screen.getByText(/Paso 2 de 4 · faltan ≈/)).toBeInTheDocument();
    expect(screen.getByText('1.404,90 tokens reservados')).toBeInTheDocument();
    const steps = screen.getByRole('list', { name: 'Etapas del proceso' });
    expect(within(steps).getByText('Transcribir').closest('[aria-current="step"]')).not.toBeNull();
    expect(within(steps).getByText('Necesita tu revisión')).toBeInTheDocument();
    const tabs = screen.getByRole('navigation', { name: 'Secciones del proyecto' });
    expect(within(tabs).getByText('Clips').closest('[aria-disabled="true"]')).not.toBeNull();
    expect(within(tabs).getByRole('link', { name: 'Actividad' })).toBeInTheDocument();
    // Nothing to do yet: the header has no primary action.
    expect(screen.queryByRole('link', { name: 'Revisar clips' })).toBeNull();
  });

  it('en espera por demanda: lo dice en ámbar y aclara que la reserva se devuelve si falla', async () => {
    open('En espera en la transcripción', '');
    expect(await screen.findByText(/En espera hace \d+ min\./)).toBeInTheDocument();
    expect(screen.getByText('Hay mucha demanda. Tu video sigue en la fila y arranca solo; no tenés que hacer nada.')).toBeInTheDocument();
    expect(screen.getByText(/se devuelven si falla/)).toBeInTheDocument();
  });

  it('listo para revisar: la acción principal lleva a la Revisión', async () => {
    const { id } = open('Podcast Ep. 42', '');
    const cta = await screen.findByRole('link', { name: 'Revisar clips' });
    expect(cta).toHaveAttribute('href', `/proyectos/${id}/revision`);
    expect(screen.getByText(/Falta tu revisión\./)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Clips sugeridos' })).toBeInTheDocument();
  });

  it.each([
    ['Sin revisar: no alcanzó', 'No alcanzó el saldo para renderizar sin revisar', 'Comprar tokens'],
    ['Sin revisar: el plan', 'Tu plan no permite renderizar estos clips sin revisar', 'Ver planes'],
  ])('«Renderizar sin revisar» detenido (%s)', async (title, notice, link) => {
    open(title, '');
    expect(await screen.findByText(notice)).toBeInTheDocument();
    expect(screen.getByText(/Revisá y aprobá los clips que quieras\./)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: link })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Revisar clips' })).toBeInTheDocument();
  });

  it('«Renderizar sin revisar» en curso: avisa que el render quedó reservado', async () => {
    open('Sin revisar: render reservado', '');
    // Waits for the project and then for the wallet: give it room when the machine is busy.
    expect(await screen.findByText('Reservamos el render de los clips', undefined, { timeout: 8000 })).toBeInTheDocument();
  }, 20_000);

  it('error: mensaje de la sección 4, devolución, contacto y «Crear de nuevo»', async () => {
    const { id } = open('Falló: AINoSpeechDetectedError', '');
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('No encontramos voz en el video. OneCreator elige clips a partir de lo que se dice.')).toBeInTheDocument();
    expect(within(alert).getByText(/Te devolvimos/)).toBeInTheDocument();
    expect(within(alert).getByRole('link', { name: /Ver en Movimientos/ })).toHaveAttribute('href', '/uso/movimientos');
    expect(within(alert).getByRole('link', { name: /Escribir a soporte/ })).toHaveAttribute('href', expect.stringContaining('mailto:'));
    expect(within(alert).getByRole('link', { name: 'Crear de nuevo' })).toHaveAttribute('href', `/proyectos/nuevo?desde=${id}`);
    expect(screen.getByText(/Se detuvo en el paso 2/)).toBeInTheDocument();
    expect(screen.getByText('3 pasos no llegaron a empezar')).toBeInTheDocument();
  });

  it('error sin datos del costo (backend de hoy): no dice nada sobre la plata', async () => {
    open('Falló: AINoSpeechDetectedError', '', 'todos-los-estados', 'lucia', (project) => {
      delete project.cost;
    });
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(/No encontramos voz en el video/)).toBeInTheDocument();
    expect(within(alert).queryByText(/devolvimos|cobr/i)).toBeNull();
    expect(within(alert).queryByRole('link', { name: /Ver en Movimientos/ })).toBeNull();
  });

  it('AutoRenderNotPaid: lo ya cobrado no se niega, y ofrece comprar tokens y ver los clips en vez de crear de nuevo', async () => {
    const { id } = open('Falló: AutoRenderNotPaid', '');
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(/No alcanzó el saldo para renderizar los clips que faltaban/)).toBeInTheDocument();
    expect(within(alert).queryByText(/no se cobró|devolvimos/i)).toBeNull();
    expect(within(alert).getByRole('link', { name: 'Comprar tokens' })).toHaveAttribute('href', '/uso/comprar');
    expect(within(alert).getByRole('link', { name: 'Ver clips' })).toHaveAttribute('href', `/proyectos/${id}/clips`);
    expect(screen.queryByRole('link', { name: 'Crear de nuevo' })).toBeNull();
    expect(screen.getByText('No alcanzó el saldo para renderizar los clips que faltaban.')).toBeInTheDocument();
  });

  it('AutoRenderNotPaid visto por un Editor: «Comprar tokens» queda deshabilitado', async () => {
    open('Falló: AutoRenderNotPaid', '', 'todos-los-estados', 'carla');
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByRole('button', { name: 'Comprar tokens' })).toHaveAttribute('aria-disabled', 'true');
  });

  it('la etapa en curso muestra su hora de inicio y lo que lleva', async () => {
    const started = new Date(Date.now() - 75_000);
    open('Clase 3', '', 'todos-los-estados', 'lucia', (project) => {
      project.stage_timings = { ...project.stage_timings, transcribed: { started_at: started.toISOString(), finished_at: null, duration_s: null } };
    });
    const steps = await screen.findByRole('list', { name: 'Etapas del proceso' });
    const row = within(steps).getByText('Transcribir').closest('li');
    if (!row) throw new Error('sin la fila');
    expect(within(row).getByText('En curso')).toBeInTheDocument();
    expect(within(row).getByText(formatTime(started, { seconds: true }))).toBeInTheDocument();
    expect(within(row).getByText(/^1:1\d$/)).toBeInTheDocument();
    expect(within(row).queryByText('—')).toBeNull();
  });

  it('la etapa que falló muestra su hora de inicio y cuánto duró', async () => {
    const started = new Date(Date.now() - 600_000);
    open('Webinar de lanzamiento', '', 'estudio-norte', 'lucia', (project) => {
      project.stage_timings = { ...project.stage_timings, transcribed: { started_at: started.toISOString(), finished_at: new Date(started.getTime() + 90_000).toISOString(), duration_s: null } };
    });
    const steps = await screen.findByRole('list', { name: 'Etapas del proceso' });
    const row = within(steps).getByText('Falló').closest('li');
    if (!row) throw new Error('sin la fila');
    expect(within(row).getByText(formatTime(started, { seconds: true }))).toBeInTheDocument();
    expect(within(row).getByText('1:30')).toBeInTheDocument();
  });

  it('un reintento interno del pipeline no se muestra como falla', async () => {
    open('Clase 3', '', 'todos-los-estados', 'lucia', (project) => {
      project.pipeline_stage_status = { ...project.pipeline_stage_status, transcribed: 'failed' };
      project.pipeline_error_code = 'RetryableAIError';
    });
    const steps = await screen.findByRole('list', { name: 'Etapas del proceso' });
    expect(within(steps).getByText('Transcribir').closest('[aria-current="step"]')).not.toBeNull();
    expect(within(steps).queryByText('Falló')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getAllByText('Transcribiendo').length).toBeGreaterThan(0);
  });

  it('el aviso del plan no ofrece «Ver planes» a quien no puede cambiarlo', async () => {
    open('Sin revisar: el plan', '', 'todos-los-estados', 'carla');
    expect(await screen.findByText('Tu plan no permite renderizar estos clips sin revisar')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Ver planes' })).toBeNull();
  });

  it('error sin `cost` (el backend de hoy): la devolución sale de la actividad del proyecto', async () => {
    open('Falló: AINoSpeechDetectedError', '', 'todos-los-estados', 'lucia', (project, db) => {
      const refund = db.activity.find((entry) => entry.project === project.id && entry.type === 'tokens_refunded');
      if (!refund) throw new Error('El proyecto sembrado no tiene su devolución en la actividad');
      refund.amount = 123;
      project.cost = null;
    });
    const alert = await screen.findByRole('alert');
    expect(await within(alert).findByText(/Te devolvimos/)).toHaveTextContent('Te devolvimos 123 tokens.');
    expect(within(alert).getByRole('link', { name: /Ver en Movimientos/ })).toHaveAttribute('href', '/uso/movimientos');
  });

  it('la moderación no se pudo usar (ModerationBlockedError): no culpa al contenido del video', async () => {
    open('Falló: ModerationBlockedError', '');
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(/Algo falló de nuestro lado/)).toBeInTheDocument();
    expect(within(alert).getByRole('link', { name: /Escribir a soporte/ })).toBeInTheDocument();
    expect(screen.queryByText(/no cumple nuestras políticas/)).toBeNull();
    // The amount returned is right there: the message does not say it a second time.
    expect(await within(alert).findByText(/Te devolvimos/)).toBeInTheDocument();
    expect(within(alert).queryByText(/Ya te devolvimos/)).toBeNull();
  });

  it('creación cobrada y render devuelto: muestra lo que volvió (de la actividad) y no lo dice dos veces', async () => {
    open('Falló: ModerationBlockedError', '', 'todos-los-estados', 'lucia', (project, db) => {
      const refund = db.activity.find((entry) => entry.project === project.id && entry.type === 'tokens_refunded');
      if (!refund) throw new Error('El proyecto sembrado no tiene su devolución en la actividad');
      // The refund is of a render reservation; the creation was charged.
      refund.amount = 9;
      project.cost = { amount: 20, state: 'charged', transaction_id: null };
    });
    const alert = await screen.findByRole('alert');
    expect(await within(alert).findByText(/Te devolvimos/)).toHaveTextContent('Te devolvimos 9 tokens.');
    expect(within(alert).getByText('Algo falló de nuestro lado. Podés intentarlo de nuevo.')).toBeInTheDocument();
    expect(within(alert).queryByText(/Ya te devolvimos/)).toBeNull();
    expect(within(alert).getByRole('link', { name: /Ver en Movimientos/ })).toBeInTheDocument();
  });

  it('error de moderación: no dice la categoría y ofrece escribirnos', async () => {
    open('Falló: UnsafeContentError', '');
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(/no cumple nuestras políticas/)).toBeInTheDocument();
    expect(within(alert).getByRole('link', { name: /Escribinos/ })).toBeInTheDocument();
  });

  it('listo: tira de clips, proceso plegado y lo que aplicó el prompt', async () => {
    const { id } = open('Charla en la UTN', '');
    expect(await screen.findByRole('link', { name: 'Ver clips' })).toHaveAttribute('href', `/proyectos/${id}/clips`);
    expect(screen.getByText('Listo con errores')).toBeInTheDocument();
    expect(screen.getByText('Creado con IA')).toBeInTheDocument();
    expect(screen.getByText('Lo que aplicamos')).toBeInTheDocument();
    expect(screen.getByText('Layout Fondo desenfocado')).toBeInTheDocument();
    expect(screen.getByText('Tu plan no lo incluye.')).toBeInTheDocument();
    // The prompt asked for "clips de 30 s": listed, not passed over (rehearsal 9).
    expect(screen.getByText('Duración de los clips')).toBeInTheDocument();
    expect(screen.getByText(/Todavía no se puede pedir una duración/)).toBeInTheDocument();
    // The note is there with a list too: what the AI did not understand is in neither.
    expect(screen.getByText(/Si algo de tu pedido no está en ninguna de las dos listas/)).toBeInTheDocument();
    expect(screen.queryByText(/Aplicamos todo lo que pediste/)).toBeNull();
    expect(screen.getByText('Ver pasos')).toBeInTheDocument();
  });

  it('prompt sin nada descartado: no dice que aplicó todo lo pedido (ensayo 8)', async () => {
    open('Prompt aplicado sin nada afuera', '');
    expect(await screen.findByText('Lo que no pudimos aplicar')).toBeInTheDocument();
    // The model had dropped «formato cuadrado» and the screen said «Aplicamos todo lo que pediste.»
    expect(screen.queryByText(/Aplicamos todo lo que pediste/)).toBeNull();
    expect(screen.getByText('No dejamos afuera nada de lo que entendimos.')).toBeInTheDocument();
    expect(screen.getByText(/Si algo de tu pedido no está en ninguna de las dos listas, no lo llegamos a interpretar/)).toBeInTheDocument();
  });

  it('reintentando: la cabecera y el paso lo dicen (ensayo 8)', async () => {
    open('Paso 4: reintentando la selección', '');
    expect(await screen.findByText(/Paso 4 de 4 · Reintentando \(2 de 4\)… · faltan ≈ \d+ s para revisar/)).toBeInTheDocument();
    expect(screen.getByText('Reintentando')).toBeInTheDocument();
    expect(screen.getByText('Tuvimos un problema y lo estamos intentando de nuevo: intento 2 de 4.')).toBeInTheDocument();
  });

  it('renombrar desde el lápiz guarda el título nuevo', async () => {
    const { user } = open('Vlog Mendoza', '');
    await user.click(await screen.findByRole('button', { name: 'Renombrar el proyecto' }));
    const dialog = screen.getByRole('dialog', { name: 'Renombrar el proyecto' });
    const input = within(dialog).getByLabelText('Nombre');
    await user.clear(input);
    await user.type(input, 'Vlog Mendoza, día 2');
    await user.click(within(dialog).getByRole('button', { name: 'Guardar' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Vlog Mendoza, día 2' })).toBeInTheDocument();
    expect(await screen.findByText('Proyecto renombrado')).toBeInTheDocument();
  });

  it('borrar: el diálogo avisa que no se devuelve nada y vuelve a Proyectos', async () => {
    // (The publication of the scenario that is going out has finished: with one uploading, deleting answers 409.)
    const { user, id } = open('Vlog Mendoza', '', undefined, undefined, (project, db) => {
      for (const post of db.posts) if (post.clip.project_id === project.id && post.status === 'PROCESSING') post.status = 'PUBLISHED';
    });
    await user.click(await screen.findByRole('button', { name: /Más acciones: renombrar/ }));
    await user.click(screen.getByRole('menuitem', { name: 'Borrar' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText(/Se borran el video, los clips y las publicaciones programadas/)).toBeInTheDocument();
    expect(within(dialog).getByText(/No se devuelve nada de lo ya cobrado/)).toBeInTheDocument();
    const requests: string[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'GET') requests.push(request.url);
    });
    await user.click(within(dialog).getByRole('button', { name: 'Borrar proyecto' }));
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith('/proyectos'));
    // The screen keeps the last data: no skeleton, no 404 and no request for a project that is gone.
    expect(screen.getByRole('heading', { level: 1, name: 'Vlog Mendoza' })).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(screen.queryByRole('heading', { name: /Esta página no existe/ })).toBeNull();
    expect(screen.queryByLabelText('Cargando el proyecto')).toBeNull();
    expect(requests.some((url) => url.includes(`/projects/${id}/`) && !url.includes('activity'))).toBe(false);
  });

  it('Lector: el menú y renombrar quedan deshabilitados, no ocultos', async () => {
    open('Vlog Mendoza', '', 'rol-lector', 'diego');
    expect(await screen.findByRole('button', { name: /Más acciones: renombrar/ })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('button', { name: 'Renombrar el proyecto' })).toHaveAttribute('aria-disabled', 'true');
  });

  it('Editor: puede borrar sus proyectos y no los de otros', async () => {
    const mine = open('Vlog Mendoza', '', 'rol-editor', 'carla');
    await mine.user.click(await screen.findByRole('button', { name: /Más acciones: renombrar/ }));
    expect(screen.getByRole('menuitem', { name: 'Borrar' })).not.toHaveAttribute('aria-disabled', 'true');
  });

  it('Editor: «Borrar» de un proyecto ajeno queda deshabilitado', async () => {
    const other = open('Podcast Ep. 42', '', 'rol-editor', 'carla');
    await other.user.click(await screen.findByRole('button', { name: /Más acciones: renombrar/ }));
    expect(screen.getByRole('menuitem', { name: 'Borrar' })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('menuitem', { name: 'Renombrar' })).not.toHaveAttribute('aria-disabled', 'true');
  });

  it('un proyecto que no existe muestra el 404', async () => {
    signIn('estudio-norte');
    renderScreen(
      <ProjectShell projectId="00000007-0000-4000-8000-00000000ffff">
        <p>contenido</p>
      </ProjectShell>,
    );
    expect(await screen.findByRole('heading', { name: /Esta página no existe/ })).toBeInTheDocument();
    expect(screen.queryByText('contenido')).toBeNull();
  });

  it('servidor caído: banner con Reintentar y un título', async () => {
    signIn('servidor-caido');
    renderScreen(
      <ProjectShell projectId="00000007-0000-4000-8000-000000000005">
        <p>contenido</p>
      </ProjectShell>,
    );
    expect(await screen.findByRole('button', { name: 'Reintentar' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: 'Proyecto' })).toBeInTheDocument();
  });
});

describe('D3 · Clips', () => {
  it('muestra las tarjetas con su estado y dónde están publicadas; en esta pestaña no hay acción principal', async () => {
    open('Vlog Mendoza', 'clips', 'estudio-norte');
    const list = await screen.findByRole('list');
    expect(within(list).getAllByRole('listitem')).toHaveLength(6);
    expect(screen.queryByRole('link', { name: 'Ver clips' })).toBeNull();
    expect(screen.getByRole('group', { name: 'Filtrar clips por estado' })).toBeInTheDocument();
    expect(within(list).getAllByText('Programado').length).toBeGreaterThan(0);
  });

  it('con thumbnail_url la tarjeta muestra la miniatura, y al pasar el mouse reproduce preview_url', async () => {
    const { user } = open('Vlog Mendoza', 'clips', 'estudio-norte', 'lucia', (project) => {
      const clip = project.clips.find((item) => item.status === 'completed');
      if (!clip) throw new Error('falta un clip listo');
      clip.title = 'Clip con miniatura';
      clip.thumbnail_url = 'https://media.test/videos/clip.jpg';
      clip.preview_url = 'https://media.test/videos/clip.mp4';
    });
    const list = await screen.findByRole('list');
    const tile = within(list).getByRole('heading', { name: 'Clip con miniatura' }).closest('li');
    if (!tile) throw new Error('falta la tarjeta');
    expect(tile.querySelector('img')).toHaveAttribute('src', 'https://media.test/videos/clip.jpg');
    expect(tile.querySelector('video')).toBeNull();
    await user.hover(tile);
    expect(tile.querySelector('video')).toHaveAttribute('src', 'https://media.test/videos/clip.mp4');
  });

  it('sin miniatura ni preview_url (null) la tarjeta se queda con el dibujo', async () => {
    const { user } = open('Vlog Mendoza', 'clips', 'estudio-norte');
    const list = await screen.findByRole('list');
    const tile = within(list).getAllByRole('listitem')[0];
    if (!tile) throw new Error('falta la tarjeta');
    await user.hover(tile);
    expect(tile.querySelector('img')).toBeNull();
    expect(tile.querySelector('video')).toBeNull();
  });

  it('un clip publicado en una red y programado en otra muestra las dos marcas y cuenta en «Programados» (ensayo 8, hallazgo 9)', async () => {
    let title = '';
    const { user } = open('Vlog Mendoza', 'clips', 'estudio-norte', 'lucia', (project, db) => {
      const published = db.posts.find((post) => post.clip.project_id === project.id && post.status === 'PUBLISHED');
      if (!published) throw new Error('falta una publicada');
      title = published.clip.title;
      // Only this clip has something on its way.
      db.posts = db.posts.filter((post) => post.clip.project_id !== project.id || !['SCHEDULED', 'QUEUED', 'PROCESSING'].includes(post.status));
      db.posts.push({ ...published, id: '00000009-0000-4000-8000-00000000aaaa', platform: published.platform === 'INSTAGRAM_REELS' ? 'YOUTUBE_SHORTS' : 'INSTAGRAM_REELS', status: 'SCHEDULED', publish_at: new Date(Date.now() + 86_400_000).toISOString(), post_url: null });
    });
    const chips = await screen.findByRole('group', { name: 'Filtrar clips por estado' });
    const tile = within(await screen.findByRole('list'))
      .getAllByRole('listitem')
      .find((item) => item.textContent?.includes(title));
    if (!tile) throw new Error('falta la tarjeta');
    expect(within(tile).getByText('Publicado')).toBeInTheDocument();
    expect(within(tile).getByText('Programado')).toBeInTheDocument();
    expect(within(tile).getByText(/^Sale el /)).toBeInTheDocument();
    expect(within(chips).getByRole('button', { name: /^Programados/ })).toHaveTextContent('1');
    await user.click(within(chips).getByRole('button', { name: /^Programados/ }));
    const items = within(screen.getByRole('list')).getAllByRole('listitem');
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent(title);
  });

  it('filtra por estado', async () => {
    const { user } = open('Vlog Mendoza', 'clips', 'estudio-norte');
    const chips = await screen.findByRole('group', { name: 'Filtrar clips por estado' });
    await user.click(within(chips).getByRole('button', { name: /^Publicados/ }));
    const items = within(screen.getByRole('list')).getAllByRole('listitem');
    expect(items.length).toBeGreaterThan(0);
    for (const item of items) expect(within(item).getByText('Publicado')).toBeInTheDocument();
  });

  it('seleccionar varios y publicar abre el panel con ?publicar=<ids>', async () => {
    const { user, id } = open('Vlog Mendoza', 'clips', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: 'Seleccionar' }));
    const bar = screen.getByRole('toolbar', { name: 'Acciones para los clips seleccionados' });
    expect(within(bar).getByText(/seleccionados/)).toHaveTextContent('0 seleccionados');
    expect(within(bar).getByRole('button', { name: 'Publicar' })).toBeDisabled();
    const boxes = screen.getAllByRole('checkbox');
    await user.click(boxes[0] as HTMLElement);
    await user.click(boxes[1] as HTMLElement);
    expect(within(bar).getByText(/seleccionados/)).toHaveTextContent('2 seleccionados');
    await user.click(within(bar).getByRole('button', { name: 'Publicar' }));
    expect(nav.push).toHaveBeenCalledTimes(1);
    expect(nav.push.mock.calls[0]?.[0]).toMatch(new RegExp(`^/proyectos/${id}/clips\\?publicar=[0-9a-f-]{36},[0-9a-f-]{36}$`));
    await user.click(within(bar).getByRole('button', { name: 'Cancelar' }));
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0);
  });

  it('descargar un clip pide el link firmado y lo baja', async () => {
    const { user } = open('Vlog Mendoza', 'clips', 'estudio-norte');
    const buttons = await screen.findAllByRole('button', { name: /^Descargar «/ });
    await user.click(buttons[0] as HTMLElement);
    await waitFor(() => expect(downloads.url).toHaveBeenCalledWith(expect.stringMatching(/^data:video\/mp4/), expect.stringMatching(/\.mp4$/)));
    expect(await screen.findByText('Clip descargado')).toBeInTheDocument();
  });

  it('«Descargar todo» baja el .zip', async () => {
    const { user } = open('Vlog Mendoza', 'clips', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: /Descargar todo/ }));
    await waitFor(() => expect(downloads.url).toHaveBeenCalledWith(expect.stringMatching(/^data:application\/zip/), 'vlog-mendoza.zip'));
  });

  it('cada clip listo se puede publicar y editar', async () => {
    const { user, id } = open('Vlog Mendoza', 'clips', 'estudio-norte');
    const first = (await screen.findAllByRole('listitem'))[0] as HTMLElement;
    expect(within(first).getByRole('link', { name: /^Editar «/ })).toHaveAttribute('href', expect.stringMatching(new RegExp(`^/proyectos/${id}/clips/[0-9a-f-]{36}$`)));
    await user.click(within(first).getByRole('button', { name: 'Publicar' }));
    expect(nav.push.mock.calls[0]?.[0]).toMatch(/\?publicar=[0-9a-f-]{36}$/);
  });

  it('reintentar un clip con error es pago: muestra el costo, se confirma y reserva los tokens', async () => {
    const { user, id } = open('Charla en la UTN', 'clips', 'estudio-norte');
    expect(await screen.findByText('No se pudo generar y no se cobró. Reintentar cuesta tokens.')).toBeInTheDocument();
    expect(screen.queryByText(/no gasta tokens/i)).toBeNull();
    const failed = loadDb().projects.find((item) => item.id === id)?.clips.find((clip) => clip.status === 'failed');
    if (!failed) throw new Error('falta el clip fallido');
    await user.click(screen.getByRole('button', { name: 'Reintentar' }));
    // The same "Confirmar costo" of every paid action: nothing was sent yet.
    const dialog = await screen.findByRole('dialog', { name: 'Reintentar el clip' });
    expect(within(dialog).getByText(failed.title)).toBeInTheDocument();
    expect(within(dialog).getByText('Total')).toBeInTheDocument();
    expect(within(dialog).getByText('Saldo después')).toBeInTheDocument();
    expect(loadDb().projects.find((item) => item.id === id)?.status).toBe('partial');
    await user.click(within(dialog).getByRole('button', { name: 'Reintentar' }));
    // The toast says what was reserved.
    const reservation = await waitFor(() => {
      const found = loadDb().transactions.find((item) => item.description === `Reintento de clip: ${failed.title}`);
      if (!found) throw new Error('todavía no reservó');
      return found;
    });
    expect(reservation.status).toBe('RESERVED');
    expect(await screen.findByText(/^Reintentando el clip\. Reservamos [\d.,]+ tokens?; si vuelve a fallar, te los devolvemos\.$/)).toBeInTheDocument();
    expect(await screen.findByText('Renderizando…')).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: 'Reintentar el clip' })).toBeNull();
  });

  it('reintentar: cancelar el costo no manda nada', async () => {
    const { user, id } = open('Charla en la UTN', 'clips', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: 'Reintentar' }));
    const dialog = await screen.findByRole('dialog', { name: 'Reintentar el clip' });
    await user.click(within(dialog).getByRole('button', { name: 'Cancelar' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Reintentar el clip' })).toBeNull());
    const project = loadDb().projects.find((item) => item.id === id);
    expect(project?.status).toBe('partial');
    expect(loadDb().transactions.some((item) => item.description.startsWith('Reintento de clip'))).toBe(false);
  });

  it('reintentar sin saldo abre «No te alcanza el saldo» en vez de confirmar', async () => {
    const { user } = open('Charla en la UTN', 'clips', 'estudio-norte', 'lucia', (_project, db) => {
      for (const wallet of db.wallets) wallet.available_balance = 0;
    });
    const button = await screen.findByRole('button', { name: 'Reintentar' });
    // The balance is read before the click decides.
    await waitFor(() => expect(loadDb().wallets[0]?.available_balance).toBe(0));
    await new Promise((resolve) => setTimeout(resolve, 200));
    await user.click(button);
    expect(await screen.findByRole('alertdialog', { name: 'No te alcanza el saldo' })).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: 'Reintentar el clip' })).toBeNull();
  });

  it('reintentar mientras el proyecto ya renderiza: el diálogo muestra el motivo del servidor y no se cobra dos veces', async () => {
    const { user, id } = open('Charla en la UTN', 'clips', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: 'Reintentar' }));
    const dialog = await screen.findByRole('dialog', { name: 'Reintentar el clip' });
    // Someone else started a render of this project meanwhile.
    const db = loadDb();
    const project = db.projects.find((item) => item.id === id);
    if (project) project.status = 'rendering';
    saveDb(db);
    await user.click(within(dialog).getByRole('button', { name: 'Reintentar' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('El proyecto se está renderizando: esperá a que termine para cambiarlo.');
    expect(loadDb().transactions.some((item) => item.description.startsWith('Reintento de clip'))).toBe(false);
  });

  it('después de reintentar, la pantalla sigue consultando hasta que el clip termina', async () => {
    const { user } = open('Charla en la UTN', 'clips', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: 'Reintentar' }));
    await user.click(within(await screen.findByRole('dialog', { name: 'Reintentar el clip' })).getByRole('button', { name: 'Reintentar' }));
    expect(await screen.findByText('Renderizando…')).toBeInTheDocument();
    finishRenders();
    // Nothing else is touched: only the 5 s poll can bring the new state.
    await waitFor(() => expect(screen.queryByText('Renderizando…')).toBeNull(), { timeout: 9000 });
    expect(within(screen.getByRole('list')).getAllByText('Listo')).toHaveLength(6);
  }, 20_000);

  it('después de publicar, la tarjeta pasa de «Programado» a «Publicado» sola', async () => {
    // Ensayo 6: Clips said «Listo» after publishing. With the clip's `posts`, its card follows them.
    let postId = '';
    open('Charla en la UTN', 'clips', 'estudio-norte', 'lucia', (project, db) => {
      const clip = project.clips.find((item) => item.status === 'completed' && !db.posts.some((post) => post.video_clip === item.id));
      const model = db.posts[0];
      if (!clip || !model) throw new Error('falta un clip listo sin publicaciones');
      clip.title = 'Recién publicado';
      // «Publicar ahora» left it in the queue: the simulation sends it a few seconds later.
      const post = structuredClone(model);
      Object.assign(post, {
        id: '00000000-0000-4000-8000-00000000e601', video_clip: clip.id, workspace: project.workspace, platform: 'TIKTOK', status: 'QUEUED',
        publish_at: new Date().toISOString(), error_log: null, error_code: null, error_message: null, post_url: null,
        _sim: { startedAt: Date.now() },
      });
      post.clip = { ...post.clip, id: clip.id, title: clip.title, project_id: project.id, project_title: project.title };
      db.posts.push(post);
      postId = post.id;
    });
    const tile = (await screen.findByRole('heading', { name: 'Recién publicado' })).closest('li');
    if (!tile) throw new Error('falta la tarjeta');
    expect(within(tile).getByText('Programado')).toBeInTheDocument();

    const db = loadDb();
    const post = db.posts.find((item) => item.id === postId);
    if (post?._sim) post._sim.startedAt -= 600_000;
    saveDb(db);
    // Nothing else is touched: only the 5 s poll while it goes out can bring the new state.
    await waitFor(() => expect(within(tile).getByText('Publicado')).toBeInTheDocument(), { timeout: 9000 });
  }, 20_000);

  it('borrar un proyecto que está renderizando: el diálogo muestra el motivo del servidor y el proyecto sigue', async () => {
    const { user, id } = open('Charla en la UTN', '', 'estudio-norte', 'lucia', (project) => {
      project.status = 'rendering';
      project.pipeline_stage = 'render_dispatched';
      for (const clip of project.clips) if (clip.status === 'failed') clip.status = 'rendering';
    });
    await user.click(await screen.findByRole('button', { name: /Más acciones: renombrar/ }));
    await user.click(screen.getByRole('menuitem', { name: 'Borrar' }));
    const dialog = await screen.findByRole('alertdialog');
    await user.click(within(dialog).getByRole('button', { name: 'Borrar proyecto' }));
    expect(await within(dialog).findByText('El proyecto se está procesando: esperá a que termine para borrarlo.')).toBeInTheDocument();
    expect(within(dialog).queryByText('No pudimos borrar el proyecto.')).toBeNull();
    expect(nav.replace).not.toHaveBeenCalled();
    expect(loadDb().projects.some((item) => item.id === id)).toBe(true);
  });

  it('dos descargas a la vez: bajan los dos archivos y los dos botones vuelven a quedar disponibles', async () => {
    open('Vlog Mendoza', 'clips', 'estudio-norte');
    const buttons = await screen.findAllByRole('button', { name: /^Descargar «/ });
    const [first, second] = buttons as [HTMLElement, HTMLElement];
    // Both start before either link comes back.
    fireEvent.click(first);
    fireEvent.click(second);
    expect(first).toBeDisabled();
    expect(second).toBeDisabled();
    await waitFor(() => expect(downloads.url).toHaveBeenCalledTimes(2), { timeout: 8000 });
    expect(new Set(downloads.url.mock.calls.map((call) => call[1])).size).toBe(2);
    await waitFor(() => expect(first).toBeEnabled());
    await waitFor(() => expect(second).toBeEnabled());
  }, 20_000);

  it('una vista previa que ya está lista no se pide de nuevo', async () => {
    const posts: string[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'POST' && request.url.includes('/preview/')) posts.push(request.url);
    });
    const { user } = open('Podcast Ep. 42', 'clips', 'estudio-norte', 'lucia', (project, db) => {
      for (const clip of project.clips) {
        db.previews.push({
          preview_id: `00000000-0000-4000-8000-${clip.id.slice(-12)}`,
          clip_id: clip.id,
          status: 'ready',
          url: 'mock://previews/lista.mp4',
          expires_at: new Date(Date.now() + 3_600_000).toISOString(),
          error_code: null,
          cost_tokens: 0,
          simplified: { height: 360, face_tracking: false, silence_removal: false },
          _startedAt: Date.now() - 60_000,
        });
      }
    });
    const first = (await screen.findAllByRole('listitem'))[0] as HTMLElement;
    await user.click(within(first).getByRole('button', { name: 'Vista previa' }));
    const dialog = await screen.findByRole('dialog', { name: 'Vista previa' });
    expect(await within(dialog).findByRole('group', { name: /^Vista previa: / })).toBeInTheDocument();
    expect(posts).toEqual([]);
  });

  it('los clips sin renderizar de un proyecto que ya no espera revisión no ofrecen «Revisar clips»', async () => {
    open('Falló: AutoRenderNotPaid', 'clips');
    expect((await screen.findAllByText('Sugerido')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('link', { name: 'Revisar clips' })).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Vista previa' }).length).toBeGreaterThan(0);
  });

  it('borrar un clip pide confirmación', async () => {
    const { user } = open('Vlog Mendoza', 'clips', 'estudio-norte');
    const first = (await screen.findAllByRole('listitem'))[0] as HTMLElement;
    await user.click(within(first).getByRole('button', { name: /^Más acciones de/ }));
    await user.click(screen.getByRole('menuitem', { name: 'Borrar' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText(/se cancelan sus publicaciones programadas/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Borrar clip' }));
    expect(await screen.findByText('Clip borrado')).toBeInTheDocument();
    await waitFor(() => expect(within(screen.getByRole('list')).getAllByRole('listitem')).toHaveLength(5));
  });

  it('clips sugeridos: se puede pedir la vista previa gratis (PTE-03)', async () => {
    const { user } = open('Podcast Ep. 42', 'clips', 'estudio-norte');
    expect(await screen.findByText('Estos clips todavía no se renderizaron')).toBeInTheDocument();
    const first = screen.getAllByRole('listitem')[0] as HTMLElement;
    expect(within(first).getByText('Sugerido')).toBeInTheDocument();
    await user.click(within(first).getByRole('button', { name: 'Vista previa' }));
    const dialog = await screen.findByRole('dialog', { name: 'Vista previa' });
    expect(await within(dialog).findByText(/En la fila…|Armando la vista previa…/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Es gratis y no reserva tokens/)).toBeInTheDocument();
  });

  it('Lector (R2): descarga, pero Seleccionar, Publicar y Editar quedan deshabilitados con el motivo', async () => {
    open('Vlog Mendoza', 'clips', 'rol-lector', 'diego');
    expect(await screen.findByRole('button', { name: 'Seleccionar' })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('button', { name: /Descargar todo/ })).not.toHaveAttribute('aria-disabled');
    const first = screen.getAllByRole('listitem')[0] as HTMLElement;
    expect(within(first).getByRole('button', { name: 'Publicar' })).toHaveAttribute('aria-disabled', 'true');
    expect(within(first).getByRole('button', { name: /^Editar «/ })).toHaveAttribute('aria-disabled', 'true');
    expect(within(first).getByRole('button', { name: /^Descargar «/ })).toBeEnabled();
  });

  it('sin clips todavía: estado vacío con el camino al proceso', async () => {
    open('Paso 1', 'clips');
    expect(await screen.findByText('Todavía no hay clips')).toBeInTheDocument();
  });

  it('revisión sin sugerencias: invita a elegir los momentos', async () => {
    const { id } = open('Revisión sin sugerencias', 'clips');
    expect(await screen.findByText('No encontramos momentos para sugerir')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Elegir momentos' })).toHaveAttribute('href', `/proyectos/${id}/revision`);
  });

  it('un video completo no tiene Clips: va a Resultado', async () => {
    const { id } = open('Tutorial de Notion', 'clips', 'estudio-norte');
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith(`/proyectos/${id}/resultado`));
  });
});

describe('D1e · Transcripción', () => {
  it('busca, cuenta las coincidencias y avanza con Enter', async () => {
    const { user } = open('Vlog Mendoza', 'transcripcion', 'estudio-norte');
    const input = await screen.findByRole('searchbox', { name: 'Buscar en la transcripción' });
    await user.type(input, 'clientes');
    const status = await screen.findByText(/^1 de \d+$/);
    const total = Number(status.textContent?.split(' de ')[1]);
    expect(total).toBeGreaterThan(1);
    expect(document.querySelectorAll('mark').length).toBeGreaterThan(0);
    expect(document.querySelectorAll('mark[data-current]')).toHaveLength(1);
    await user.keyboard('{Enter}');
    expect(await screen.findByText(`2 de ${total}`)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Resultado anterior' }));
    expect(await screen.findByText(`1 de ${total}`)).toBeInTheDocument();
  }, 20_000);

  it('sin resultados: lo dice y deja el texto como estaba', async () => {
    const { user } = open('Vlog Mendoza', 'transcripcion', 'estudio-norte');
    await user.type(await screen.findByRole('searchbox'), 'aconcagua');
    expect(await screen.findByText('No encontramos «aconcagua» en este video.')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Transcripción completa' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Borrar la búsqueda' }));
    await waitFor(() => expect(screen.queryByText(/No encontramos «/)).toBeNull());
  }, 20_000);

  it('marca los tramos que se volvieron clip y exporta .txt y .srt', async () => {
    const { user } = open('Vlog Mendoza', 'transcripcion', 'estudio-norte');
    expect((await screen.findAllByRole('group', { name: /^Tramo del clip «/ })).length).toBeGreaterThan(0);
    expect(screen.getByText('Dónde están los clips')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Descargar .txt' }));
    expect(downloads.text).toHaveBeenCalledWith(expect.any(String), 'vlog-mendoza.txt');
    await user.click(screen.getByRole('button', { name: 'Descargar .srt' }));
    expect(downloads.text).toHaveBeenLastCalledWith(expect.stringMatching(/^1\n00:00:0\d,\d{3} --> /), 'vlog-mendoza.srt', expect.any(String));
  });

  it('en un video completo, el tramo lleva a Resultado', async () => {
    const { id } = open('Tutorial de Notion', 'transcripcion', 'estudio-norte');
    const links = await screen.findAllByRole('link', { name: /Ver resultado/ });
    expect(links.at(-1)).toHaveAttribute('href', `/proyectos/${id}/resultado`);
  });

  it('todavía sin transcribir, o fallido antes: estado vacío', async () => {
    open('Paso 1', 'transcripcion');
    expect(await screen.findByText('Todavía no hay transcripción')).toBeInTheDocument();
  });
});

describe('D1f · Actividad', () => {
  it('lista quién hizo qué por día, los movimientos y cómo se calculó el costo', async () => {
    open('Vlog Mendoza', 'actividad', 'estudio-norte');
    expect(await screen.findByText('Quién hizo qué, de lo más nuevo a lo más viejo')).toBeInTheDocument();
    expect(screen.getAllByText(/Creó el proyecto/).length).toBe(1);
    const table = screen.getByRole('table', { name: 'Movimientos de tokens del proyecto' });
    expect(within(table).getByText('Cobrado')).toBeInTheDocument();
    // The reservation of that charge says it was charged, instead of reading as a second debit.
    expect(within(table).getByText('Reserva cobrada')).toBeInTheDocument();
    expect(within(table).queryByText('Reservado')).toBeNull();
    expect(await screen.findByText('Total cobrado')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Ver todos los movimientos del workspace/ })).toHaveAttribute('href', '/uso/movimientos');
  });

  /** Replaces the activity of the project with the token items of one reservation, as the backend sends them. */
  const withMovements = (rows: Array<[type: 'tokens_reserved' | 'tokens_charged' | 'tokens_refunded', description: string, amount: number]>, state: 'charged' | 'partially_charged' | 'refunded') =>
    open('Vlog Mendoza', 'actividad', 'estudio-norte', 'lucia', (project, db) => {
      db.activity = db.activity.filter((entry) => entry.project !== project.id);
      rows.forEach(([type, description, amount], index) =>
        db.activity.unshift({ project: project.id, actor: null, id: `00000000-0000-4000-8000-00000000a00${index}`, type, created_at: `2026-11-27T10:0${index}:00Z`, description, amount, reservation_state: state }),
      );
    });
  /** [concept, badge, amount as shown] of each row of the table, newest first. */
  const tableRows = async () => {
    const table = await screen.findByRole('table', { name: 'Movimientos de tokens del proyecto' });
    return within(table)
      .getAllByRole('row')
      .slice(1)
      .map((row) => {
        const cells = within(row).getAllByRole('cell');
        return [cells[1]?.querySelector('span')?.textContent, cells[2]?.textContent, cells[3]?.textContent];
      });
  };
  /** [text of the event, badge and amount] of each event of the timeline, newest first. */
  const timeline = () => {
    const feed = screen.getByRole('heading', { name: 'Actividad', level: 2 }).closest('section');
    if (!feed) throw new Error('sin la actividad');
    return within(feed)
      .getAllByRole('listitem')
      .map((event) => [...event.querySelectorAll('p')].map((p) => p.textContent?.replace(/\s+/g, ' ').trim()));
  };

  it('reserva cobrada entera: la reserva y el cobro se leen como un solo cobro', async () => {
    withMovements(
      [
        ['tokens_reserved', 'Reserva por el render', -18],
        ['tokens_charged', 'Cobro del render', -18],
      ],
      'charged',
    );
    expect(await tableRows()).toEqual([
      ['Cobro del render', 'Cobrado', '−18'],
      ['Reserva por el render', 'Reserva cobrada', '18'],
    ]);
    expect(screen.getByText('Ya cobrada: es el mismo monto del cobro, no otro.')).toBeInTheDocument();
    expect(timeline()).toEqual([
      ['OneCreator · Cobro del render', 'Cobrado −18 tokens'],
      ['OneCreator · Reserva por el render', 'Reserva cobrada 18 tokens'],
    ]);
  });

  it('reserva devuelta: la reserva sigue con su signo, no queda un «+20» suelto', async () => {
    withMovements(
      [
        ['tokens_reserved', 'Reserva por el procesamiento', -20],
        ['tokens_refunded', 'Devolución de la reserva', 20],
      ],
      'refunded',
    );
    expect(await tableRows()).toEqual([
      ['Devolución de la reserva', 'Devuelto', '+20'],
      ['Reserva por el procesamiento', 'Reserva devuelta', '−20'],
    ]);
    expect(timeline()).toEqual([
      ['OneCreator · Devolución de la reserva', 'Devuelto +20 tokens'],
      ['OneCreator · Reserva por el procesamiento', 'Reserva devuelta −20 tokens'],
    ]);
  });

  it('reserva cobrada en parte: el único monto con signo es lo que bajó el saldo', async () => {
    withMovements(
      [
        ['tokens_reserved', 'Reserva por el render', -12],
        ['tokens_charged', 'Cobro del render', -8],
        ['tokens_refunded', 'Devolución por los clips que no se generaron', 4],
      ],
      'partially_charged',
    );
    expect(await tableRows()).toEqual([
      ['Devolución por los clips que no se generaron', 'No cobrado', '4'],
      ['Cobro del render', 'Cobrado', '−8'],
      ['Reserva por el render', 'Reserva cobrada en parte', '12'],
    ]);
    expect(screen.getByText('Lo que sobró de la reserva: no se cobró.')).toBeInTheDocument();
    expect(timeline()).toEqual([
      ['OneCreator · Devolución por los clips que no se generaron', 'No cobrado 4 tokens'],
      ['OneCreator · Cobro del render', 'Cobrado −8 tokens'],
      ['OneCreator · Reserva por el render', 'Reserva cobrada en parte 12 tokens'],
    ]);
  });

  it('sin costo de creación pero con el cobro de un render, no dice que no tiene costo', async () => {
    open('Vlog Mendoza', 'actividad', 'estudio-norte', 'lucia', (project, db) => {
      // A [DEMO] project after approving its review: nothing was charged to create it, and its render was.
      project.cost = null;
      const base = { project: project.id, actor: null };
      db.activity = db.activity.filter((entry) => entry.project !== project.id);
      db.activity.unshift(
        { ...base, id: '00000000-0000-4000-8000-00000000a001', type: 'tokens_reserved', created_at: '2026-11-27T10:00:00Z', description: 'Reserva por el render', amount: -18, reservation_state: 'charged' },
        { ...base, id: '00000000-0000-4000-8000-00000000a002', type: 'tokens_charged', created_at: '2026-11-27T10:02:00Z', description: 'Cobro del render', amount: -18 },
      );
    });
    const how = (await screen.findByRole('heading', { name: 'Cómo se calculó' })).closest('section');
    if (!how) throw new Error('sin la tarjeta');
    expect(await within(how).findByText('Total cobrado')).toBeInTheDocument();
    expect(within(how).getByText('Cobro del render')).toBeInTheDocument();
    expect(within(how).getByText('18 tokens')).toBeInTheDocument();
    expect(within(how).getByText(/Crear este proyecto no tuvo costo/)).toBeInTheDocument();
    expect(screen.queryByText('Este proyecto no tiene un costo asociado.')).toBeNull();
  });

  it('sin costo y sin movimientos, dice que no tiene un costo asociado', async () => {
    open('Vlog Mendoza', 'actividad', 'estudio-norte', 'lucia', (project, db) => {
      project.cost = null;
      db.activity = db.activity.filter((entry) => entry.project !== project.id || entry.amount === null);
    });
    expect(await screen.findByText('Este proyecto no tiene un costo asociado.')).toBeInTheDocument();
    expect(screen.getByText('Este proyecto todavía no movió tokens.')).toBeInTheDocument();
  });

  it('un proyecto fallido muestra la devolución', async () => {
    open('Webinar de lanzamiento', 'actividad', 'estudio-norte');
    const table = await screen.findByRole('table', { name: 'Movimientos de tokens del proyecto' });
    expect(within(table).getByText('Devuelto')).toBeInTheDocument();
    expect(await screen.findByText('Total devuelto')).toBeInTheDocument();
    expect(screen.getByText('1 devolución en este proyecto.')).toBeInTheDocument();
  });

  it('vuelve a leer la actividad cuando cambia el estado del proyecto', async () => {
    const { user } = open('Charla en la UTN', 'actividad', 'estudio-norte');
    expect(await screen.findByText('Quién hizo qué, de lo más nuevo a lo más viejo')).toBeInTheDocument();
    expect(screen.queryByText(/Reintentó el clip/)).toBeNull();
    // Somebody retries the failed clip elsewhere: the project changes on its next read.
    change('Charla en la UTN', (project, db) => {
      const failed = project.clips.find((clip) => clip.status === 'failed');
      if (!failed) throw new Error('sin clip fallido');
      failed.status = 'rendering';
      db.activity.unshift({ id: '00000000-0000-4000-8000-00000000abcd', project: project.id, type: 'clip_retried', actor: null, created_at: new Date().toISOString(), description: 'Reintentó el clip «uno»', amount: null });
    });
    await user.click(screen.getByRole('button', { name: 'Renombrar el proyecto' }));
    const dialog = screen.getByRole('dialog', { name: 'Renombrar el proyecto' });
    await user.type(within(dialog).getByLabelText('Nombre'), ' 2');
    await user.click(within(dialog).getByRole('button', { name: 'Guardar' }));
    expect(await screen.findByText(/Reintentó el clip «uno»/)).toBeInTheDocument();
  });

  it('Editor: ve la actividad, pero no entra a los movimientos del workspace', async () => {
    open('Vlog Mendoza', 'actividad', 'rol-editor', 'carla');
    expect(await screen.findByRole('button', { name: /Ver todos los movimientos del workspace/ })).toHaveAttribute('aria-disabled', 'true');
  });
});

describe('D5 · Resultado del video completo', () => {
  it('un reproductor, los detalles y Descargar como acción principal', async () => {
    const { user } = open('Tutorial de Notion', 'resultado', 'estudio-norte');
    expect(await screen.findByRole('group', { name: /^Reproductor: Tutorial de Notion/ })).toBeInTheDocument();
    expect(screen.getByText('Este proyecto no tiene revisión: editamos el video completo.')).toBeInTheDocument();
    expect(screen.getByText('9:16 vertical')).toBeInTheDocument();
    expect(screen.getByText('1080 × 1920')).toBeInTheDocument();
    expect(screen.getByText('Minimalista')).toBeInTheDocument();
    expect(within(screen.getByRole('navigation', { name: 'Secciones del proyecto' })).getByRole('link', { name: 'Resultado' })).toHaveAttribute('aria-current', 'page');
    await user.click(screen.getByRole('button', { name: 'Descargar' }));
    await waitFor(() => expect(downloads.url).toHaveBeenCalled());
    expect(await screen.findByText('Video descargado')).toBeInTheDocument();
  });

  it('Publicar abre el panel con el único clip', async () => {
    const { user, id } = open('Tutorial de Notion', 'resultado', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: /^Publicar/ }));
    expect(nav.push.mock.calls[0]?.[0]).toMatch(new RegExp(`^/proyectos/${id}/resultado\\?publicar=[0-9a-f-]{36}$`));
  });

  describe('el layout de un render nuevo y «Zoom guiado (IA)»', () => {
    const layoutSelect = async (edit?: (project: MockProject) => void) => {
      const { user } = open('Tutorial de Notion', 'resultado', 'estudio-norte', 'lucia', edit);
      await user.click(await screen.findByRole('button', { name: /Volver a renderizar con otro estilo/ }));
      const style = await screen.findByRole('dialog', { name: 'Volver a renderizar con otro estilo' });
      return { user, select: within(style).getByLabelText('Layout') as HTMLSelectElement };
    };

    it('las opciones salen de las de «Nuevo proyecto», más el layout que el proyecto ya tiene', () => {
      expect(rerenderLayouts('fill', false)).not.toContain('guided_zoom');
      expect(rerenderLayouts('fill', true).at(-1)).toBe('guided_zoom');
      for (const enabled of [false, true]) expect(rerenderLayouts('guided_zoom', enabled).filter((layout) => layout === 'guided_zoom')).toHaveLength(1);
    });

    it('«Automático (IA)» sale de la misma lista: solo con su flag, o si el proyecto ya lo tiene', () => {
      expect(rerenderLayouts('fill', false, false)).not.toContain('auto');
      expect(rerenderLayouts('fill', false, true)[0]).toBe('auto');
      expect(rerenderLayouts('fill', true, true)).toEqual(expect.arrayContaining(['auto', 'guided_zoom']));
      for (const enabled of [false, true]) expect(rerenderLayouts('auto', false, enabled).filter((layout) => layout === 'auto')).toHaveLength(1);
    });

    it('apagado en el backend, no se ofrece', async () => {
      const { select } = await layoutSelect();
      expect(within(select).getByRole('option', { name: 'Trending' })).toBeInTheDocument();
      expect(within(select).queryByRole('option', { name: 'Zoom guiado (IA)' })).not.toBeInTheDocument();
    });

    it('apagado, un proyecto que ya lo tiene lo muestra como está', async () => {
      const { select } = await layoutSelect((project) => {
        project.render_layout = 'guided_zoom';
      });
      expect(select.value).toBe('guided_zoom');
      expect(within(select).getAllByRole('option', { name: 'Zoom guiado (IA)' })).toHaveLength(1);
    });

    it('prendido, se ofrece y se puede elegir', async () => {
      MOCK_SETTINGS.guidedZoomEnabled = true;
      const { user, select } = await layoutSelect();
      await waitFor(() => expect(within(select).getByRole('option', { name: 'Zoom guiado (IA)' })).toBeInTheDocument());
      await user.selectOptions(select, 'guided_zoom');
      expect(select.value).toBe('guided_zoom');
    });
  });

  it('volver a renderizar con otro estilo muestra el costo antes de confirmar', async () => {
    const { user } = open('Tutorial de Notion', 'resultado', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: /Volver a renderizar con otro estilo/ }));
    const style = await screen.findByRole('dialog', { name: 'Volver a renderizar con otro estilo' });
    await user.selectOptions(within(style).getByLabelText('Estilo de edición'), 'hormozi');
    await waitFor(() => expect(within(style).getByRole('button', { name: 'Ver el costo' })).toBeEnabled());
    await user.click(within(style).getByRole('button', { name: 'Ver el costo' }));
    const cost = await screen.findByRole('dialog', { name: 'Volver a renderizar' });
    expect(within(cost).getByText('Total')).toBeInTheDocument();
    expect(within(cost).getByText('Saldo después')).toBeInTheDocument();
    await user.click(within(cost).getByRole('button', { name: 'Renderizar' }));
    expect(await screen.findByText('Render en marcha. Te avisamos cuando termine.')).toBeInTheDocument();
    expect(await screen.findByText('Estamos editando tu video…')).toBeInTheDocument();
  });

  it('con saldo bajo, volver a renderizar abre «No te alcanza el saldo» antes de confirmar', async () => {
    signIn('saldo-bajo');
    const db = loadDb();
    const wallet = db.wallets.find((item) => item.available_balance > 0);
    if (wallet) wallet.available_balance = 1;
    saveDb(db);
    const id = (await import('./test-utils')).projectId('Tutorial de Notion');
    nav.pathname = `/proyectos/${id}/resultado`;
    renderScreen(
      <ProjectShell projectId={id}>
        <ResultScreen projectId={id} />
      </ProjectShell>,
    );
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: /Volver a renderizar con otro estilo/ }));
    const style = await screen.findByRole('dialog', { name: 'Volver a renderizar con otro estilo' });
    await waitFor(() => expect(within(style).getByRole('button', { name: 'Ver el costo' })).toBeEnabled());
    await user.click(within(style).getByRole('button', { name: 'Ver el costo' }));
    // The estimate already does not fit: D2 opens before anything is confirmed or sent.
    expect(await screen.findByText('No te alcanza el saldo')).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: 'Volver a renderizar' })).toBeNull();
  });

  it('un video sin voz se edita igual y avisa que salió sin subtítulos', async () => {
    open('Video sin voz', 'resultado');
    expect(await screen.findByText('No encontramos voz en el video: se editó igual, sin subtítulos.')).toBeInTheDocument();
  });

  it('mientras renderiza: sin vista previa y sin acciones todavía', async () => {
    open('Video completo renderizando', 'resultado');
    expect(await screen.findByText('Estamos editando tu video…')).toBeInTheDocument();
    expect(screen.getByText(/No hay vista previa: el video final sale enseguida/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Publicar/ })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.queryByRole('button', { name: 'Descargar' })).toBeNull();
  });

  it('si el render falló y ya se devolvió: no ofrece un reintento gratis, sino crear de nuevo o volver a renderizar con costo', async () => {
    const { id } = open('Video completo que no se pudo generar', 'resultado');
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('El video no se pudo generar')).toBeInTheDocument();
    expect(within(alert).getByText(/Te devolvimos/)).toBeInTheDocument();
    expect(within(alert).getByRole('link', { name: 'Crear de nuevo' })).toHaveAttribute('href', `/proyectos/nuevo?desde=${id}`);
    expect(screen.queryByRole('button', { name: 'Reintentar' })).toBeNull();
    expect(screen.queryByText(/no gasta tokens/i)).toBeNull();
    const again = screen.getByRole('button', { name: /Volver a renderizar con otro estilo/ });
    expect(again).not.toHaveAttribute('aria-disabled');
    expect(await within(again).findByText(/tokens$/)).toBeInTheDocument();
  });

  it('el Resumen del video completo fallido tampoco promete un reintento gratis', async () => {
    open('Video completo que no se pudo generar', '');
    expect(await screen.findByText(/Este video no se puede reintentar/)).toBeInTheDocument();
    expect(screen.queryByText(/no gasta tokens/i)).toBeNull();
  });

  it('después de volver a renderizar, la pantalla sigue al render hasta que termina', async () => {
    const { user } = open('Tutorial de Notion', 'resultado', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: /Volver a renderizar con otro estilo/ }));
    const style = await screen.findByRole('dialog', { name: 'Volver a renderizar con otro estilo' });
    await waitFor(() => expect(within(style).getByRole('button', { name: 'Ver el costo' })).toBeEnabled());
    await user.click(within(style).getByRole('button', { name: 'Ver el costo' }));
    await user.click(within(await screen.findByRole('dialog', { name: 'Volver a renderizar' })).getByRole('button', { name: 'Renderizar' }));
    expect(await screen.findByText(/Se actualiza cada 5 s/)).toBeInTheDocument();
    finishRenders();
    expect(await screen.findByRole('button', { name: 'Descargar' }, { timeout: 9000 })).toBeInTheDocument();
  }, 20_000);

  it('un proyecto de clips no tiene Resultado: va a Clips', async () => {
    const { id } = open('Vlog Mendoza', 'resultado', 'estudio-norte');
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith(`/proyectos/${id}/clips`));
  });
});

describe('Brand kit del proyecto: el render lo aplica, guardarlo es gratis y los clips lo toman al renderizar de nuevo', () => {
  /** Every request the screen sends from now on, as `METHOD path`. */
  function recordRequests() {
    const sent: string[] = [];
    server.events.on('request:start', ({ request }) => {
      sent.push(`${request.method} ${new URL(request.url).pathname}`);
    });
    return sent;
  }
  const balanceOf = () => loadDb().wallets.map((wallet) => [wallet.available_balance, wallet.reserved_balance]);

  it('D5: los detalles dicen qué aplica el kit; cambiarlo se guarda sin diálogo de costo ni render y avisa que falta renderizar', async () => {
    const { user, id } = open('Tutorial de Notion', 'resultado', 'estudio-norte');
    const details = await screen.findByRole('region', { name: 'Detalles' });
    expect(within(details).getByText(BRAND_KIT_APPLIES)).toBeInTheDocument();
    const movements = loadDb().transactions.length;
    const balances = balanceOf();
    const sent = recordRequests();

    await user.click(within(details).getByRole('button', { name: 'Cambiar el brand kit' }));
    const dialog = await screen.findByRole('dialog', { name: 'Cambiar el brand kit' });
    expect(within(dialog).getByText(BRAND_KIT_FREE)).toBeInTheDocument();
    expect(within(dialog).getByText(BRAND_KIT_APPLIES)).toBeInTheDocument();
    await user.selectOptions(within(dialog).getByLabelText('Brand kit'), await within(dialog).findByRole('option', { name: 'Gaming nocturno' }));
    await user.click(within(dialog).getByRole('button', { name: 'Guardar' }));

    expect(await screen.findByText('Brand kit guardado. No se cobró nada: los clips lo toman cuando los volvés a renderizar.')).toBeInTheDocument();
    expect(await within(details).findByRole('link', { name: 'Gaming nocturno' })).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText('Total')).toBeNull();
    expect(sent.filter((line) => !line.startsWith('GET '))).toEqual([`PATCH /api/v1/projects/${id}/`]);
    expect(loadDb().transactions).toHaveLength(movements);
    expect(balanceOf()).toEqual(balances);
    expect(screen.queryByText('Estamos editando tu video…')).toBeNull();
    // «Gaming nocturno» draws other colors and no logo: the video it has is not the saved style any more.
    expect(await within(details).findByText(`${BRAND_KIT_APPLIES} ${BRAND_KIT_PENDING}`)).toBeInTheDocument();
  });

  it('D1: la configuración aplicada dice qué aplica el brand kit y se puede quitar gratis', async () => {
    const { user, id } = open('Vlog Mendoza', '', 'estudio-norte');
    const config = await screen.findByRole('region', { name: 'Configuración aplicada' });
    expect(within(config).getByText('Estudio Norte')).toBeInTheDocument();
    expect(within(config).getByText(BRAND_KIT_APPLIES)).toBeInTheDocument();
    const movements = loadDb().transactions.length;
    const sent = recordRequests();

    await user.click(within(config).getByRole('button', { name: 'Cambiar el brand kit' }));
    const dialog = await screen.findByRole('dialog', { name: 'Cambiar el brand kit' });
    await user.selectOptions(within(dialog).getByLabelText('Brand kit'), 'Sin brand kit');
    await user.click(within(dialog).getByRole('button', { name: 'Guardar' }));

    expect(await screen.findByText('El proyecto quedó sin brand kit. Los clips lo pierden cuando los volvés a renderizar.')).toBeInTheDocument();
    expect(await within(config).findByText('Sin brand kit')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(sent.filter((line) => !line.startsWith('GET '))).toEqual([`PATCH /api/v1/projects/${id}/`]);
    expect(loadDb().transactions).toHaveLength(movements);
    expect(loadDb().projects.find((item) => item.id === id)?.brand_kit).toBeNull();
  });

  it('volver a renderizar con otro estilo dice que ese render aplica el brand kit del proyecto', async () => {
    const { user } = open('Tutorial de Notion', 'resultado', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: /Volver a renderizar con otro estilo/ }));
    const style = await screen.findByRole('dialog', { name: 'Volver a renderizar con otro estilo' });
    expect(within(style).getByText(BRAND_KIT_RERENDER_NOTE)).toBeInTheDocument();
    expect(within(style).queryByLabelText('Brand kit')).toBeNull();
  });

  it('sin cambiar nada, sobre clips que no tienen el estilo guardado, no dice que saldría el mismo video', async () => {
    // Its clip was rendered without the kit the project has now: the same style is another video.
    const { user } = open('Tutorial de Notion', 'resultado', 'estudio-norte', 'lucia', (project) => {
      for (const clip of project.clips) if (clip.s3_object_key) clip._renderedStyle = { kit_logo: '', kit_font: '', kit_primary_color: '', kit_secondary_color: '' };
    });
    await user.click(await screen.findByRole('button', { name: /Volver a renderizar con otro estilo/ }));
    const style = await screen.findByRole('dialog', { name: 'Volver a renderizar con otro estilo' });
    expect(within(style).getByText(RERENDER_APPLIES_SAVED)).toBeInTheDocument();
    expect(within(style).queryByText(/saldría el mismo video/)).toBeNull();
  });

  it('con los clips al día y sin cambiar nada, sí dice que saldría el mismo video', async () => {
    const { user } = open('Tutorial de Notion', 'resultado', 'estudio-norte');
    await user.click(await screen.findByRole('button', { name: /Volver a renderizar con otro estilo/ }));
    const style = await screen.findByRole('dialog', { name: 'Volver a renderizar con otro estilo' });
    expect(within(style).getByText('Todavía no cambiaste nada: saldría el mismo video.')).toBeInTheDocument();
  });

  /** Its kit has a logo no render can draw (too large to decode): the render marked it. */
  const logoUnusable = (project: MockProject, db: MockDb) => {
    for (const kit of db.brandKits) if (kit.id === project.brand_kit) kit.logo_unusable = true;
    // Rendered since, without the logo: the style its file has is the one the project reads.
    for (const clip of project.clips) if (clip.s3_object_key) clip._renderedStyle = renderStyle(project, db.brandKits);
  };

  it('un logo que no se puede dibujar: el proyecto lo dice junto al kit, y volver a renderizar no promete aplicarlo', async () => {
    const { user, id } = open('Tutorial de Notion', 'resultado', 'estudio-norte', 'lucia', logoUnusable);
    const details = await screen.findByRole('region', { name: 'Detalles' });
    expect(await within(details).findByText(BRAND_KIT_LOGO_UNUSABLE)).toBeInTheDocument();
    // The clip is not outdated for a logo no render can give it.
    expect(within(details).queryByText(new RegExp(BRAND_KIT_PENDING.slice(0, 40)))).toBeNull();
    expect(serializeProject(loadDb(), loadDb().projects.find((item) => item.id === id) as MockProject, { full: false }).render_outdated).toBe(false);

    await user.click(await screen.findByRole('button', { name: /Volver a renderizar con otro estilo/ }));
    const style = await screen.findByRole('dialog', { name: 'Volver a renderizar con otro estilo' });
    expect(await within(style).findByText(BRAND_KIT_LOGO_UNUSABLE)).toBeInTheDocument();
    expect(within(style).getByText(BRAND_KIT_RERENDER_NOTE_PARTIAL)).toBeInTheDocument();
    expect(within(style).queryByText(BRAND_KIT_RERENDER_NOTE)).toBeNull();
    expect(within(style).queryByText(RERENDER_APPLIES_SAVED)).toBeNull();
    expect(within(style).getByText('Todavía no cambiaste nada: saldría el mismo video.')).toBeInTheDocument();
  });

  it('D1: el logo que no se puede dibujar también se dice en la configuración aplicada', async () => {
    open('Vlog Mendoza', '', 'estudio-norte', 'lucia', logoUnusable);
    const config = await screen.findByRole('region', { name: 'Configuración aplicada' });
    expect(await within(config).findByText(BRAND_KIT_LOGO_UNUSABLE)).toBeInTheDocument();
  });

  const rendering = (project: MockProject) => {
    project.status = 'rendering';
  };

  it('D5: mientras el video renderiza, «Cambiar» el brand kit espera y dice por qué', async () => {
    const { user } = open('Tutorial de Notion', 'resultado', 'estudio-norte', 'lucia', rendering);
    const details = await screen.findByRole('region', { name: 'Detalles' });
    const change = within(details).getByRole('button', { name: 'Cambiar el brand kit' });
    expect(change).toHaveAttribute('aria-disabled', 'true');
    await user.hover(change);
    expect(await screen.findByText(BRAND_KIT_WAITS_RENDER)).toBeInTheDocument();
    await user.click(change);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('D1: mientras el proyecto renderiza, «Cambiar» el brand kit espera', async () => {
    open('Vlog Mendoza', '', 'estudio-norte', 'lucia', rendering);
    const config = await screen.findByRole('region', { name: 'Configuración aplicada' });
    expect(within(config).getByRole('button', { name: 'Cambiar el brand kit' })).toHaveAttribute('aria-disabled', 'true');
  });

  it('un Lector ve el aviso pero no puede cambiarlo', async () => {
    open('Tutorial de Notion', 'resultado', 'rol-lector', 'diego');
    const details = await screen.findByRole('region', { name: 'Detalles' });
    expect(within(details).getByText(BRAND_KIT_APPLIES)).toBeInTheDocument();
    expect(within(details).getByRole('button', { name: 'Cambiar el brand kit' })).toHaveAttribute('aria-disabled', 'true');
  });
});

describe('Volver a renderizar: formato, layout, caras y subtítulos', () => {
  /** The bodies of the rerenders the screen sends from now on. */
  function recordRerenders() {
    const bodies: unknown[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'POST' && /\/rerender\/$/.test(new URL(request.url).pathname)) void request.clone().json().then((body) => bodies.push(body));
    });
    return bodies;
  }
  async function openDialog(edit?: (project: MockProject) => void) {
    const { user, id } = open('Tutorial de Notion', 'resultado', 'estudio-norte', 'lucia', (project) => {
      Object.assign(project, { aspect_ratio: '9:16', editing_style: 'dynamic', render_layout: 'fill', add_subtitles: true, subtitle_size: 'medium', subtitle_position: 'bottom', subtitle_color: '#FFFFFF', subtitle_words_per_segment: 3, use_facetracking: true, remove_silences: false, pip_corner: 'bottom-right', trending_color: '#FF2D55', trending_text: '' });
      edit?.(project);
    });
    await user.click(await screen.findByRole('button', { name: /Volver a renderizar con otro estilo/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Volver a renderizar con otro estilo' });
    return { user, id, dialog };
  }
  const confirm = async (user: ReturnType<typeof userEvent.setup>, dialog: HTMLElement) => {
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Ver el costo' })).toBeEnabled());
    await user.click(within(dialog).getByRole('button', { name: 'Ver el costo' }));
    const cost = await screen.findByRole('dialog', { name: 'Volver a renderizar' });
    await user.click(within(cost).getByRole('button', { name: 'Renderizar' }));
    expect(await screen.findByText('Render en marcha. Te avisamos cuando termine.')).toBeInTheDocument();
    return cost;
  };

  it('ofrece el formato, el layout, las caras y el color y la posición de los subtítulos, con lo que tiene el proyecto', async () => {
    const { dialog } = await openDialog();
    const format = within(dialog).getByRole('group', { name: 'Formato de salida' });
    expect(within(format).getByRole('button', { name: '9:16 Vertical' })).toHaveAttribute('aria-pressed', 'true');
    expect(within(format).getByRole('button', { name: '1:1 Cuadrado' })).toHaveAttribute('aria-pressed', 'false');
    expect(within(format).getByRole('button', { name: '16:9 Horizontal' })).toBeInTheDocument();
    expect(within(dialog).getByLabelText('Estilo de edición')).toHaveValue('dynamic');
    expect(within(dialog).getByLabelText('Layout')).toHaveValue('fill');
    expect(within(dialog).getByRole('switch', { name: /^Seguir caras/ })).toBeChecked();
    expect(within(dialog).getByRole('switch', { name: /^Quitar silencios/ })).not.toBeChecked();
    expect(within(dialog).getByLabelText('Posición de los subtítulos')).toHaveValue('bottom');
    expect(within(within(dialog).getByRole('group', { name: 'Color de los subtítulos' })).getByRole('button', { name: 'Blanco' })).toHaveAttribute('aria-pressed', 'true');
    expect(within(dialog).getByText('Todavía no cambiaste nada: saldría el mismo video.')).toBeInTheDocument();
    // Options of a layout only with that layout.
    expect(within(dialog).queryByLabelText('Esquina de la cámara')).toBeNull();
    expect(within(dialog).queryByLabelText('Texto arriba del video')).toBeNull();
    expect(within(dialog).queryByRole('group', { name: 'Color del borde' })).toBeNull();
  });

  it('manda el formato, el layout con su esquina, las caras y los subtítulos elegidos; el proyecto queda con ellos', async () => {
    const { user, id, dialog } = await openDialog();
    const sent = recordRerenders();
    await user.click(within(dialog).getByRole('button', { name: '16:9 Horizontal' }));
    await user.selectOptions(within(dialog).getByLabelText('Layout'), 'pip');
    expect(within(dialog).queryByText('Todavía no cambiaste nada: saldría el mismo video.')).toBeNull();
    await user.selectOptions(await within(dialog).findByLabelText('Esquina de la cámara'), 'top-left');
    await user.click(within(dialog).getByRole('switch', { name: /^Seguir caras/ }));
    await user.click(within(dialog).getByRole('switch', { name: /^Quitar silencios/ }));
    await user.selectOptions(within(dialog).getByLabelText('Posición de los subtítulos'), 'top');
    await user.click(within(within(dialog).getByRole('group', { name: 'Color de los subtítulos' })).getByRole('button', { name: 'Amarillo' }));
    await user.click(within(dialog).getByRole('button', { name: 'Una palabra más' }));
    const cost = await confirm(user, dialog);
    expect(cost).toHaveTextContent('16:9');

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual({
      aspect_ratio: '16:9',
      editing_style: 'dynamic',
      render_layout: 'pip',
      pip_corner: 'top-left',
      use_facetracking: false,
      remove_silences: true,
      add_subtitles: true,
      subtitle_size: 'medium',
      subtitle_position: 'top',
      subtitle_color: '#FFFF00',
      subtitle_words_per_segment: 4,
    });
    const saved = loadDb().projects.find((item) => item.id === id);
    expect([saved?.aspect_ratio, saved?.render_layout, saved?.pip_corner, saved?.subtitle_position, saved?.subtitle_color, saved?.status]).toEqual(['16:9', 'pip', 'top-left', 'top', '#FFFF00', 'rendering']);
  });

  it('Trending pide el color del borde y el texto, y solo entonces viajan; «Quien habla» siempre sigue caras; sin subtítulos no va su aspecto', async () => {
    const { user, dialog } = await openDialog((project) => Object.assign(project, { use_facetracking: false }));
    const sent = recordRerenders();
    await user.selectOptions(within(dialog).getByLabelText('Layout'), 'active');
    const faces = within(dialog).getByRole('switch', { name: /^Seguir caras/ });
    expect(faces).toBeChecked();
    expect(faces).toBeDisabled();
    await user.selectOptions(within(dialog).getByLabelText('Layout'), 'trending');
    expect(within(dialog).getByRole('switch', { name: /^Seguir caras/ })).not.toBeChecked();
    await user.click(within(await within(dialog).findByRole('group', { name: 'Color del borde' })).getByRole('button', { name: 'Violeta' }));
    await user.type(within(dialog).getByLabelText(/Texto arriba del video/), '  Lo que nadie te cuenta ');
    await user.click(within(dialog).getByRole('switch', { name: /^Subtítulos/ }));
    expect(within(dialog).queryByLabelText('Posición de los subtítulos')).toBeNull();
    expect(within(dialog).queryByRole('group', { name: 'Color de los subtítulos' })).toBeNull();
    await confirm(user, dialog);
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual({
      aspect_ratio: '9:16',
      editing_style: 'dynamic',
      render_layout: 'trending',
      trending_color: '#7C5CFF',
      trending_text: 'Lo que nadie te cuenta',
      use_facetracking: false,
      remove_silences: false,
      add_subtitles: false,
    });
  });

  it('muestra el costo estimado antes de confirmar y lo recalcula cuando cambia lo que se renderiza', async () => {
    signIn('estudio-norte');
    const project = await apiCall(getProject, { params: { id: projectId('Vlog Mendoza') } });
    function Case() {
      const [seconds, setSeconds] = useState<number | undefined>(60);
      return (
        <>
          <button type="button" onClick={() => setSeconds(120)}>
            Dos minutos
          </button>
          <button type="button" onClick={() => setSeconds(undefined)}>
            Los clips del proyecto
          </button>
          <RerenderDialog open onClose={() => {}} project={project} durationSeconds={seconds} />
        </>
      );
    }
    renderScreen(<Case />);
    // A clips project: the dialog says it renders everything again.
    const dialog = await screen.findByRole('dialog', { name: 'Renderizar todo de nuevo' });
    const line = within(dialog).getByText('Costo estimado').closest('p') as HTMLElement;
    expect(line).toHaveTextContent('no del formato ni del estilo');
    const amount = () => Number((line.textContent ?? '').split('Depende')[0]?.replace(/[^\d,]/g, ' ').trim().split(/\s+/)[0]?.replace(',', '.'));
    await waitFor(() => expect(amount()).toBeGreaterThan(0));
    const oneMinute = amount();
    // The format does not change the price (render_cost reads the seconds and the resolution)…
    fireEvent.click(within(dialog).getByRole('button', { name: '16:9 Horizontal' }));
    expect(amount()).toBe(oneMinute);
    // …the seconds do.
    fireEvent.click(screen.getByRole('button', { name: 'Dos minutos', hidden: true }));
    await waitFor(() => expect(amount()).toBeCloseTo(oneMinute * 2, 1));
    // Without a duration it is the sum of the clips a rerender renders.
    fireEvent.click(screen.getByRole('button', { name: 'Los clips del proyecto', hidden: true }));
    expect(rerenderSeconds(project)).toBeGreaterThan(120);
    await waitFor(() => expect(amount()).toBeGreaterThan(oneMinute * 2));
  });

  describe('en un proyecto de clips', () => {
    const published = (db: MockDb) => {
      for (const post of db.posts) if (post.status !== 'PUBLISHED' && post.status !== 'FAILED') post.status = 'PUBLISHED';
    };
    /** The dialog over «Vlog Mendoza» as the API serves it now. */
    async function openClips(edit?: (project: MockProject, db: MockDb) => void) {
      signIn('estudio-norte');
      if (edit) change('Vlog Mendoza', edit);
      const project = await apiCall(getProject, { params: { id: projectId('Vlog Mendoza') } });
      renderScreen(<RerenderDialog open onClose={() => {}} project={project} />);
      const dialog = await screen.findByRole('dialog', { name: 'Renderizar todo de nuevo' });
      return { project, dialog, user: userEvent.setup() };
    }
    const shownCost = (dialog: HTMLElement) =>
      Number(((within(dialog).getByText('Costo estimado').closest('p') as HTMLElement).textContent ?? '').split('Depende')[0]?.replace(/[^\d,]/g, ' ').trim().split(/\s+/)[0]?.replace(',', '.'));
    const toCost = async (user: ReturnType<typeof userEvent.setup>, dialog: HTMLElement) => {
      await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Ver el costo' })).toBeEnabled());
      await user.click(within(dialog).getByRole('button', { name: 'Ver el costo' }));
      return screen.findByRole('dialog', { name: 'Renderizar todo de nuevo' });
    };

    it('con publicaciones programadas (el proyecto del escenario, sin tocar) avisa de cuáles y no deja seguir', async () => {
      const { dialog, project } = await openClips();
      const waiting = project.clips.filter((clip) => (clip.posts ?? []).some((post) => ['SCHEDULED', 'QUEUED', 'PROCESSING'].includes(post.status)));
      expect(waiting.length).toBeGreaterThan(1);
      expect(rerenderPostsBlock(project)).toBe(
        `Hay publicaciones programadas de «${waiting[0]?.title}» (y ${waiting.length - 1} más): cancelalas o esperá a que salgan antes de cambiar el formato.`,
      );
      expect(within(dialog).getByText(rerenderPostsBlock(project) as string)).toBeInTheDocument();
      await waitFor(() => expect(shownCost(dialog)).toBeGreaterThan(0));
      expect(within(dialog).getByRole('button', { name: 'Ver el costo' })).toBeDisabled();
    });

    it('el costo estimado es el que reserva el render', async () => {
      const { user, dialog } = await openClips((_project, db) => published(db));
      const answers: Array<{ final_cost: string }> = [];
      server.events.on('response:mocked', ({ request, response }) => {
        if (request.method === 'POST' && /\/rerender\/$/.test(new URL(request.url).pathname)) void response.clone().json().then((body) => answers.push(body));
      });
      await waitFor(() => expect(shownCost(dialog)).toBeGreaterThan(0));
      const estimate = shownCost(dialog);
      await user.click(within(dialog).getByRole('button', { name: '1:1 Cuadrado' }));
      const cost = await toCost(user, dialog);
      await user.click(within(cost).getByRole('button', { name: 'Renderizar' }));
      await waitFor(() => expect(answers).toHaveLength(1));
      expect(Number(answers[0]?.final_cost)).toBe(estimate);
    });

    it('lo que se renderiza lo dice el backend: un borrador que un render pagó y no entregó cuenta, aunque no esté en cola', async () => {
      const { project } = await openClips((_project, db) => published(db));
      const [done, ...rest] = project.clips;
      const drafts = rest.slice(0, 2).map((clip) => ({ ...clip, status: 'draft' as const, render_queued: false }));
      const clips = [done as (typeof project.clips)[number], ...drafts];
      const seconds = clips.reduce((sum, clip) => sum + (clip.end_time - clip.start_time), 0);
      const paid = { ...project, clips, rerender: { clip_ids: clips.map((clip) => clip.id), seconds } };
      expect(rerenderClipsOf(paid).map((clip) => clip.id)).toEqual(clips.map((clip) => clip.id));
      expect(rerenderSeconds(paid)).toBe(seconds);
      // Only drafts, all paid: there is something to render.
      const onlyDrafts = { ...project, clips: drafts, rerender: { clip_ids: drafts.map((clip) => clip.id), seconds: 12 } };
      expect(rerenderSeconds(onlyDrafts)).toBe(12);
      // A backend from before the field: what the clips say.
      expect(rerenderClipsOf({ ...paid, rerender: undefined }).map((clip) => clip.id)).toEqual([done?.id]);
    });

    it('más segundos de los que el plan renderiza por vez: lo dice antes de pasar al costo', async () => {
      const { dialog } = await openClips((_project, db) => {
        published(db);
        for (const plan of db.plans) plan.max_video_duration_seconds = 60;
      });
      expect(await within(dialog).findByText(/renderiza hasta 1:00 por vez y esto suma \d+:\d\d\. Acortá o borrá clips, o cambiá de plan\./)).toBeInTheDocument();
      expect(within(dialog).getByRole('link', { name: 'Ver planes' })).toHaveAttribute('href', '/uso/planes');
      await waitFor(() => expect(shownCost(dialog)).toBeGreaterThan(0));
      expect(within(dialog).getByRole('button', { name: 'Ver el costo' })).toBeDisabled();
    });

    it('un 409 al confirmar (alguien programó una publicación mientras tanto) muestra la frase del proyecto y deja el diálogo', async () => {
      const { user, dialog } = await openClips((_project, db) => published(db));
      const cost = await toCost(user, dialog);
      change('Vlog Mendoza', (_project, db) => {
        const post = db.posts.find((item) => item.status === 'PUBLISHED');
        if (post) post.status = 'SCHEDULED';
      });
      await user.click(within(cost).getByRole('button', { name: 'Renderizar' }));
      expect(
        await within(cost).findByText('Hay clips con publicaciones programadas o en curso: cancelalas o esperá a que se publiquen antes de renderizar todo de nuevo.'),
      ).toBeInTheDocument();
      expect(loadDb().projects.find((item) => item.title.startsWith('Vlog Mendoza'))?.status).toBe('completed');
    });

    it('un 403 por duración al confirmar abre «Límite del plan» con la frase del backend', async () => {
      const { user, dialog } = await openClips((_project, db) => published(db));
      const cost = await toCost(user, dialog);
      const db = loadDb();
      for (const plan of db.plans) plan.max_video_duration_seconds = 60;
      saveDb(db);
      await user.click(within(cost).getByRole('button', { name: 'Renderizar' }));
      const limit = await screen.findByRole('alertdialog');
      expect(limit).toHaveTextContent('Tu plan permite renderizar hasta 60 segundos por vez. Acortá los clips o cambiá de plan.');
      expect(limit).toHaveTextContent('Estos clips superan lo que tu plan renderiza por vez');
      expect(limit).not.toHaveTextContent('Este video supera');
      expect(within(limit).queryByRole('button', { name: 'Cambiar opciones' })).toBeNull();
      expect(within(limit).getByRole('button', { name: 'Cerrar' })).toBeInTheDocument();
    });

    it('un 402 al confirmar abre «No te alcanza el saldo»', async () => {
      const { user, dialog } = await openClips((_project, db) => published(db));
      const cost = await toCost(user, dialog);
      const db = loadDb();
      for (const wallet of db.wallets) wallet.available_balance = 1;
      saveDb(db);
      await user.click(within(cost).getByRole('button', { name: 'Renderizar' }));
      expect(await screen.findByRole('alertdialog', { name: /No te alcanza el saldo/ })).toBeInTheDocument();
    });
  });
});
