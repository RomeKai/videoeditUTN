import { configure, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type { MockProject } from '@/api/mocks/db';
import { server } from '@/api/mocks/server';
import { loadDb, saveDb } from '@/api/mocks/state';
import { ClipsScreen } from './ClipsScreen';
import { ProjectShell } from './ProjectShell';
import { projectId, renderScreen, signIn } from './test-utils';

const nav = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), pathname: '/proyectos' }));
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: nav.push, replace: nav.replace, back: vi.fn(), refresh: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => nav.pathname,
  useSearchParams: () => new URLSearchParams(),
  useParams: () => ({}),
}));
const downloads = vi.hoisted(() => ({ url: vi.fn() }));
vi.mock('@/lib/download', async (original) => ({ ...(await original<typeof import('@/lib/download')>()), downloadUrl: downloads.url }));

configure({ asyncUtilTimeout: 8000 });
vi.setConfig({ testTimeout: 30_000 });

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
  vi.clearAllMocks();
});
afterAll(() => server.close());

const FIRST = 'https://media.test/videos/clip.mp4?X-Amz-Signature=1';
const FRESH = 'https://media.test/videos/clip.mp4?X-Amz-Signature=2';
const TITLE = 'Clip para ver';

function change(title: string, edit: (project: MockProject) => void) {
  const db = loadDb();
  const project = db.projects.find((item) => item.title.startsWith(title));
  if (!project) throw new Error(`No hay proyecto «${title}»`);
  edit(project);
  saveDb(db);
}

/** Gives the first rendered clip of the project a known title and the link of its file. */
function withRender(url: string | null, extra?: (project: MockProject) => void) {
  return (project: MockProject) => {
    const clip = project.clips.find((item) => item.status === 'completed');
    if (!clip) throw new Error('falta un clip listo');
    clip.title = TITLE;
    clip.preview_url = url;
    extra?.(project);
  };
}

function open(title: string, edit?: (project: MockProject) => void, user: Parameters<typeof signIn>[1] = 'lucia', scenario = 'estudio-norte') {
  signIn(scenario, user);
  if (edit) change(title, edit);
  const id = projectId(title);
  nav.pathname = `/proyectos/${id}/clips`;
  renderScreen(
    <ProjectShell projectId={id}>
      <ClipsScreen projectId={id} />
    </ProjectShell>,
  );
  return { id, user: userEvent.setup() };
}

async function openDialog(user: ReturnType<typeof userEvent.setup>) {
  const opener = await screen.findByRole('button', { name: `Ver «${TITLE}» en grande` });
  await user.click(opener);
  const dialog = await screen.findByRole('dialog', { name: `Clip: ${TITLE}` });
  return { opener, dialog };
}

/** How many times the project was read (the refetch that brings a fresh link). */
function countProjectReads(id: string) {
  const reads = { count: 0 };
  server.events.on('request:start', ({ request }) => {
    if (request.method === 'GET' && new URL(request.url).pathname.endsWith(`/projects/${id}/`)) reads.count += 1;
  });
  return reads;
}

describe('D3 · Ver un clip renderizado en grande', () => {
  it('«Ver» aparece solo en los clips renderizados que tienen archivo', async () => {
    open('Vlog Mendoza', (project) => {
      const [first, second] = project.clips;
      if (!first || !second) throw new Error('faltan clips');
      first.title = 'Con archivo';
      second.title = 'Sin archivo';
      second.s3_object_key = null;
      second.preview_url = null;
    });
    const list = await screen.findByRole('list');
    expect(within(list).getByRole('button', { name: 'Ver «Con archivo» en grande' })).toBeInTheDocument();
    // The hover tray has no room for one more icon («Más acciones» was pushed out of the card): the thumbnail opens it.
    expect(within(list).queryByRole('button', { name: 'Ver «Con archivo»' })).toBeNull();
    expect(within(list).queryByRole('button', { name: /^Ver «Sin archivo»/ })).toBeNull();
  });

  it('los clips sin renderizar no tienen «Ver»: siguen con la vista previa', async () => {
    open('Podcast Ep. 42');
    expect((await screen.findAllByRole('button', { name: 'Vista previa' })).length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: /^Ver «/ })).toBeNull();
  });

  it('abre el archivo renderizado en grande, con sonido, sin pedir un render; Escape lo cierra y el foco vuelve a la tarjeta', async () => {
    const writes: string[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method !== 'GET') writes.push(`${request.method} ${new URL(request.url).pathname}`);
    });
    const { user } = open('Vlog Mendoza', withRender(FIRST));
    const { opener, dialog } = await openDialog(user);
    const player = within(dialog).getByRole('group', { name: `Reproductor: ${TITLE}` });
    const video = player.querySelector('video');
    expect(video).toHaveAttribute('src', FIRST);
    expect(video?.muted).toBe(false);
    expect(within(dialog).getByRole('button', { name: 'Pantalla completa' })).toBeInTheDocument();
    // Nothing was asked from the server to watch it: no preview, no render.
    expect(writes).toEqual([]);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(opener).toHaveFocus();
  });

  it('al empezar a reproducir (el botón grande «Reproducir» desaparece) el foco sigue dentro del diálogo', async () => {
    const { user } = open('Vlog Mendoza', withRender(FIRST));
    const { dialog } = await openDialog(user);
    const video = dialog.querySelector('video') as HTMLVideoElement;
    expect(dialog.querySelector('button[aria-label="Reproducir"][tabindex="-1"]')).not.toBeNull();
    // Autoplay: the browser says the video is playing and the big play button is unmounted.
    fireEvent.play(video);
    await waitFor(() => expect(dialog.querySelector('button[tabindex="-1"]')).toBeNull());
    expect(within(dialog).getByRole('button', { name: 'Cerrar' })).toHaveFocus();
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
  });

  it.each([
    ['9:16', 'r9x16'],
    ['16:9', 'r16x9'],
    ['1:1', 'r1x1'],
  ] as const)('el tamaño sale de la proporción del proyecto (%s)', async (ratio, ratioClass) => {
    const { user } = open(
      'Vlog Mendoza',
      withRender(FIRST, (project) => {
        project.aspect_ratio = ratio;
      }),
    );
    const { dialog } = await openDialog(user);
    const player = within(dialog).getByRole('group', { name: `Reproductor: ${TITLE}` });
    expect(player).toHaveAttribute('data-size', 'large');
    expect(player).toHaveAttribute('data-ratio', ratio);
    const stage = player.querySelector('video')?.parentElement;
    expect(stage).toHaveClass('large', ratioClass);
    // The dialog follows the video instead of a fixed width.
    expect(dialog).toHaveClass('fit');
  });

  it('con el enlace vencido vuelve a leer el proyecto una sola vez y reproduce el enlace nuevo; si ese también falla, lo dice y ofrece «Reintentar»', async () => {
    const { user, id } = open('Vlog Mendoza', withRender(FIRST));
    const { dialog } = await openDialog(user);
    const reads = countProjectReads(id);
    const video = () => within(dialog).getByRole('group', { name: `Reproductor: ${TITLE}` }).querySelector('video');
    // The backend signs a new link on every answer.
    change('Vlog Mendoza', withRender(FRESH));
    fireEvent.error(video() as HTMLVideoElement);
    await waitFor(() => expect(video()).toHaveAttribute('src', FRESH));
    expect(reads.count).toBe(1);
    expect(within(dialog).queryByText('No pudimos reproducir el clip')).toBeNull();

    // The fresh link fails too: no second refetch on its own, an honest error.
    fireEvent.error(video() as HTMLVideoElement);
    expect(await within(dialog).findByText('No pudimos reproducir el clip')).toBeInTheDocument();
    expect(within(dialog).queryByRole('group', { name: `Reproductor: ${TITLE}` })).toBeNull();
    expect(reads.count).toBe(1);

    await user.click(within(dialog).getByRole('button', { name: 'Reintentar' }));
    await waitFor(() => expect(video()).toHaveAttribute('src', FRESH));
    expect(reads.count).toBe(2);
  });

  it('si no se puede leer el proyecto para renovar el enlace, muestra el error con «Reintentar»', async () => {
    const { http, HttpResponse } = await import('msw');
    const { user, id } = open('Vlog Mendoza', withRender(FIRST));
    const { dialog } = await openDialog(user);
    server.use(http.get(`*/projects/${id}/`, () => HttpResponse.json({ detail: 'caído' }, { status: 500 })));
    fireEvent.error(within(dialog).getByRole('group', { name: `Reproductor: ${TITLE}` }).querySelector('video') as HTMLVideoElement);
    expect(await within(dialog).findByText('No pudimos reproducir el clip')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Reintentar' })).toBeInTheDocument();
  });

  it('en modo mock (sin archivo real) muestra el cuadro de ejemplo, sin video ni error', async () => {
    const { user } = open('Vlog Mendoza', (project) => {
      const clip = project.clips.find((item) => item.status === 'completed');
      if (clip) clip.title = TITLE;
    });
    const { dialog } = await openDialog(user);
    const player = within(dialog).getByRole('group', { name: `Reproductor: ${TITLE}` });
    expect(player.querySelector('video')).toBeNull();
    expect(within(dialog).queryByText('No pudimos reproducir el clip')).toBeNull();
  });

  it('desde el diálogo se descarga y se publica', async () => {
    const { user } = open('Vlog Mendoza', withRender(FIRST));
    const { dialog } = await openDialog(user);
    await user.click(within(dialog).getByRole('button', { name: 'Descargar' }));
    await waitFor(() => expect(downloads.url).toHaveBeenCalledWith(expect.stringMatching(/^data:video\/mp4/), expect.stringMatching(/\.mp4$/)));
    await user.click(within(dialog).getByRole('button', { name: 'Publicar' }));
    expect(nav.push.mock.calls[0]?.[0]).toMatch(/\?publicar=[0-9a-f-]{36}$/);
    await waitFor(() => expect(screen.queryByRole('dialog', { name: `Clip: ${TITLE}` })).toBeNull());
  });

  it('Lector: mira y descarga, pero «Publicar» queda deshabilitado', async () => {
    const { user } = open('Vlog Mendoza', withRender(FIRST), 'diego', 'rol-lector');
    const { dialog } = await openDialog(user);
    expect(within(dialog).getByRole('button', { name: 'Publicar' })).toHaveAttribute('aria-disabled', 'true');
    expect(within(dialog).getByRole('button', { name: 'Descargar' })).toBeEnabled();
  });

  it('mientras se eligen clips, la miniatura no abre nada', async () => {
    const { user } = open('Vlog Mendoza', withRender(FIRST));
    await screen.findByRole('button', { name: `Ver «${TITLE}» en grande` });
    await user.click(screen.getByRole('button', { name: 'Seleccionar' }));
    expect(screen.queryByRole('button', { name: /en grande$/ })).toBeNull();
  });

  it('la vista previa gratis de un clip sin renderizar también se ve en grande y con «Pantalla completa»', async () => {
    const { user } = open('Podcast Ep. 42');
    const db = loadDb();
    const podcast = db.projects.find((item) => item.title.startsWith('Podcast Ep. 42'));
    for (const clip of podcast?.clips ?? []) {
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
    saveDb(db);
    const first = (await screen.findAllByRole('listitem'))[0] as HTMLElement;
    await user.click(within(first).getByRole('button', { name: 'Vista previa' }));
    const dialog = await screen.findByRole('dialog', { name: 'Vista previa' });
    const player = await within(dialog).findByRole('group', { name: /^Vista previa: / });
    expect(player).toHaveAttribute('data-size', 'large');
    expect(dialog).toHaveClass('fit');
    expect(within(dialog).getByRole('button', { name: 'Pantalla completa' })).toBeInTheDocument();
  });
});
