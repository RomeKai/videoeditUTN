import { expect, test, type APIRequestContext, type Page, type Response } from '@playwright/test';
import { ALL_ENDPOINTS, CONTRACT } from '../src/api/contracts';
import { ROUTE_OVERRIDES_KEY, routeOf } from '../src/api/routing';
import { expectClean, HYBRID_API_URL, HYBRID_REAL, settle, watch } from './helpers';

/**
 * Hybrid build (`NEXT_PUBLIC_API_MODE=hybrid`) against a real Django backend: the login, `/me`, the
 * projects and the brand kits come from it, and so does whatever else the build's `NEXT_PUBLIC_API_REAL` sends
 * there. With the default routing (no `E2E_HYBRID_REAL`) that is everything the contract marks as existing, today
 * every endpoint. With a list, what it leaves out is mocked in the browser: the demo's list
 * (`DEMO_API_REAL` in docker-compose.demo.yml) mocks `social`.
 *
 * It needs a backend, so it is skipped unless `E2E_HYBRID_API_URL` says where one is, with a user that
 * owns a workspace with at least one project (more than 25 to see a second page) and one brand kit: `E2E_HYBRID_EMAIL` and `E2E_HYBRID_PASSWORD`. See "Modo híbrido" in the README.
 * Which side answers each endpoint is read from the same routing the build uses (`side` below), so the spec
 * runs with the default routing and with a list such as the demo's:
 * `E2E_HYBRID_REAL="$(the DEMO_API_REAL default)"`. The list has to keep real what the spec compares with the
 * backend (`REQUIRED_REAL`); with any other list it is skipped, saying which endpoint is missing.
 */
const EMAIL = process.env.E2E_HYBRID_EMAIL ?? '';
const PASSWORD = process.env.E2E_HYBRID_PASSWORD ?? '';

test.skip(!HYBRID_API_URL, 'Sin E2E_HYBRID_API_URL no hay backend real contra el que probar el modo híbrido.');
test.skip(Boolean(HYBRID_API_URL) && (!EMAIL || !PASSWORD), 'Faltan E2E_HYBRID_EMAIL y E2E_HYBRID_PASSWORD.');

const ROUTING = { mode: 'hybrid' as const, real: HYBRID_REAL, overrides: {} };
const endpointOf = (id: string) => {
  const endpoint = ALL_ENDPOINTS.find((item) => item.id === id);
  if (!endpoint) throw new Error(`${id} no está en el contrato`);
  return endpoint;
};
/** Who answers the endpoint in this build, as `Seen.mock` reads it: null for the backend, the endpoint's id for a mock. */
const side = (id: string): string | null => (routeOf(endpointOf(id), ROUTING) === 'real' ? null : id);
/** How the dev panel shows a domain in this build (`domainRouting` in src/api/routingTable.ts). */
const domainRoute = (domain: string): 'real' | 'mock' | 'mixed' => {
  const endpoints = CONTRACT.find((group) => group.domain === domain)?.endpoints ?? [];
  const real = endpoints.filter((endpoint) => routeOf(endpoint, ROUTING) === 'real').length;
  return real === 0 ? 'mock' : real === endpoints.length ? 'real' : 'mixed';
};

/** What the spec reads from the backend to compare with the screen: a list that mocks one of these tests another thing. */
const REQUIRED_REAL = ['users.me', 'projects.list', 'brandKits.list', 'brandKits.create', 'billing.wallet', 'billing.subscription'];
const mockedButRequired = HYBRID_API_URL ? REQUIRED_REAL.filter((id) => side(id) !== null) : [];
test.skip(mockedButRequired.length > 0, `E2E_HYBRID_REAL deja simulado lo que el smoke compara con el backend: ${mockedButRequired.join(', ')}.`);

// One user and one browser-side mock database: the tests change the same backend rows.
test.describe.configure({ mode: 'serial' });

const hybrid = { apiUrl: HYBRID_API_URL, real: HYBRID_REAL };

interface Seen {
  method: string;
  path: string;
  /** The query string, without the "?". */
  query: string;
  status: number;
  /** Endpoint id when a mock answered; null when the backend did. */
  mock: string | null;
  workspaceHeader: string | undefined;
}

/** Every API answer the page got, with who gave it. */
function record(page: Page): Seen[] {
  const seen: Seen[] = [];
  page.on('response', (response: Response) => {
    const request = response.request();
    if (!response.url().startsWith(`${HYBRID_API_URL}/api/`) || request.method() === 'OPTIONS') return;
    seen.push({
      method: request.method(),
      path: new URL(response.url()).pathname,
      query: new URL(response.url()).search.slice(1),
      status: response.status(),
      mock: response.headers()['x-oc-mock'] ?? null,
      workspaceHeader: request.headers()['x-workspace-id'],
    });
  });
  return seen;
}

const answersOf = (seen: Seen[], method: string, path: string | RegExp) =>
  seen.filter((item) => item.method === method && (typeof path === 'string' ? item.path === path : path.test(item.path)));

/** The backend, asked directly from Node with the same user: what the screens must show. */
async function backend(request: APIRequestContext) {
  const login = await request.post(`${HYBRID_API_URL}/api/token/`, { data: { email: EMAIL, password: PASSWORD } });
  expect(login.ok(), 'el usuario de E2E_HYBRID_EMAIL puede iniciar sesión en el backend').toBe(true);
  const { access } = (await login.json()) as { access: string };
  const headers = { Authorization: `Bearer ${access}` };
  const get = async <T>(path: string): Promise<T> => {
    const response = await request.get(`${HYBRID_API_URL}${path}`, { headers });
    expect(response.ok(), `GET ${path}`).toBe(true);
    return (await response.json()) as T;
  };
  return {
    headers,
    userId: (JSON.parse(Buffer.from(access.split('.')[1] ?? '', 'base64url').toString()) as { user_id: string }).user_id,
    me: () => get<{ active_workspace_id: string | null; workspaces: Array<{ id: string; name: string }> }>('/api/v1/me/'),
    // A page (25, newest first), as the screen asks for it.
    projects: async () => (await get<{ results: Array<{ id: string; title: string; workspace: string; clips: Array<{ id: string; status: string }> }> }>('/api/v1/projects/')).results,
    /** The list as B2 asks for it, with a query string such as `?status_group=failed`. */
    projectsPage: (query = '') =>
      get<{
        count: number;
        next: string | null;
        results: Array<{ id: string; title: string; status: string; eta_seconds: number | null }>;
        status_counts: Record<'all' | 'in_progress' | 'to_review' | 'ready' | 'failed', number>;
      }>(`/api/v1/projects/${query}`),
    brandKits: () => get<Array<{ id: string; name: string; workspace: string }>>('/api/v1/brand-kits/'),
  };
}

async function signIn(page: Page) {
  await page.goto('/login');
  await settle(page);
  await page.getByLabel('Email').fill(EMAIL);
  await page.getByLabel('Contraseña', { exact: true }).fill(PASSWORD);
  await page.getByRole('button', { name: 'Iniciar sesión' }).click();
  await expect(page).toHaveURL(/\/proyectos$/);
  await settle(page);
}

/**
 * B2 on screen against the backend's own answers: the pages, the filters, the search and the counts are the
 * server's. Part of the first test, not one of its own: every test signs in twice and the backend lets
 * 10 logins a minute through.
 */
async function checkProjectsList(page: Page, api: Awaited<ReturnType<typeof backend>>, seen: Seen[]) {
  const first = await api.projectsPage();

  const summary = (count: number) => page.getByText(new RegExp(`de ${count} proyectos`));
  const filters = page.getByRole('group', { name: 'Filtrar por estado' });
  const chip = (name: RegExp, count: number) => expect(filters.getByRole('button', { name })).toHaveText(new RegExp(`\\D${count}$`));
  await expect(summary(first.count)).toBeVisible();
  await chip(/Todos/, first.status_counts.all);
  await chip(/En proceso/, first.status_counts.in_progress);
  await chip(/Para revisar/, first.status_counts.to_review);
  await chip(/Listos/, first.status_counts.ready);
  await chip(/Con error/, first.status_counts.failed);
  await expect(page.getByRole('table', { name: 'Proyectos del workspace' }).getByRole('row')).toHaveCount(first.results.length + 1);

  // A project being processed with an estimate says how long is left.
  const estimated = first.results.find((project) => project.status === 'ingesting' && project.eta_seconds);
  if (estimated) await expect(page.getByRole('row').filter({ hasText: estimated.title }).getByText(/≈ \d+ (min|h)/)).toBeVisible();

  // The filter: the rows and the total change, the chips do not.
  const failed = await api.projectsPage('?status_group=failed');
  await filters.getByRole('button', { name: /Con error/ }).click();
  if (failed.count > 0) {
    await expect(summary(failed.count)).toBeVisible();
    await expect(page.getByText(failed.results[0]?.title ?? '').first()).toBeVisible();
  } else await expect(page.getByText('No hay proyectos en este estado')).toBeVisible();
  await chip(/Todos/, first.status_counts.all);
  expect(new URL(page.url()).pathname).toBe('/proyectos');
  await filters.getByRole('button', { name: /Todos/ }).click();
  await expect(summary(first.count)).toBeVisible();

  // The next page, when there is one.
  if (first.next) {
    await page.getByRole('button', { name: 'Siguiente' }).click();
    await expect(page.getByText(new RegExp(`^26–\\d+ de ${first.count} proyectos`))).toBeVisible();
    const second = await api.projectsPage('?page=2');
    await expect(page.getByText(second.results[0]?.title ?? '').first()).toBeVisible();
  }

  // The search, whatever the case: the total and the chips follow it.
  const term = (first.results[0]?.title ?? '').toUpperCase();
  const found = await api.projectsPage(`?search=${encodeURIComponent(term)}`);
  expect(found.count).toBeGreaterThan(0);
  await page.getByRole('searchbox', { name: 'Buscar proyectos por título' }).fill(term);
  await expect(summary(found.count)).toBeVisible();
  await chip(/Todos/, found.status_counts.all);

  // Each thing done on screen was asked to the backend, with its own query: the whole list, the filter, the
  // search and, only when the user has more than a page of projects, the second page. (Not a count of requests:
  // that depends on how many projects the user has.)
  const lists = () => answersOf(seen, 'GET', '/api/v1/projects/');
  const asked = (check: (query: URLSearchParams) => boolean) => lists().some((item) => check(new URLSearchParams(item.query)));
  const firstPage = (query: URLSearchParams) => (query.get('page') ?? '1') === '1';
  expect(asked((query) => !query.has('status_group') && !query.has('search') && firstPage(query)), 'la lista entera').toBe(true);
  expect(asked((query) => query.get('status_group') === 'failed' && !query.has('search') && firstPage(query)), 'el filtro «Con error»').toBe(true);
  // Waited for: when the search finds every project, the total on screen is the same as before the search
  // and the line above passes before the answer (or the request, which is debounced) exists.
  await expect.poll(() => asked((query) => query.get('search')?.trim() === term.trim() && !query.has('status_group') && firstPage(query)), { message: 'la búsqueda' }).toBe(true);
  expect(asked((query) => query.get('page') === '2'), 'la segunda página, solo si hay más de una').toBe(Boolean(first.next));
  expect(lists().filter((item) => item.mock !== null || item.status !== 200)).toEqual([]);
  // Back to the whole list, for what the test checks next.
  await page.getByRole('searchbox', { name: 'Buscar proyectos por título' }).fill('');
  await expect(summary(first.count)).toBeVisible();
}


test.describe('Modo híbrido contra el backend real', () => {
  test('login, /me, proyectos, brand kits y billetera vienen del backend, y las redes de quien diga el ruteo', async ({ page, request }) => {
    const api = await backend(request);
    const me = await api.me();
    const active = me.workspaces.find((item) => item.id === me.active_workspace_id);
    expect(active, 'el usuario de prueba tiene un workspace activo en el backend').toBeDefined();
    const problems = watch(page, { hybrid });
    const seen = record(page);

    await signIn(page);
    // The session is the backend's: a real JWT, and /me is the backend's too, with its workspaces.
    expect(answersOf(seen, 'POST', '/api/token/')).toMatchObject([{ status: 200, mock: null }]);
    const stored = await page.evaluate(() => JSON.parse(window.localStorage.getItem('oc.auth') ?? '{}') as { access?: string });
    expect(stored.access?.split('.')).toHaveLength(3);
    expect(answersOf(seen, 'GET', '/api/v1/me/').length).toBeGreaterThan(0);
    expect(answersOf(seen, 'GET', '/api/v1/me/').every((item) => item.mock === null)).toBe(true);
    await expect(page.getByRole('button', { name: `Cambiar de workspace. Actual: ${active?.name ?? ''}` })).toBeVisible();

    // Projects: the list the backend gives for the user's default workspace.
    const projects = await api.projects();
    expect(projects.length, 'el usuario de prueba tiene al menos un proyecto en el backend').toBeGreaterThan(0);
    expect(answersOf(seen, 'GET', '/api/v1/projects/').at(-1)).toMatchObject({ status: 200, mock: null });
    for (const project of projects.slice(0, 3)) await expect(page.getByText(project.title).first()).toBeVisible();
    await checkProjectsList(page, api, seen);

    // Brand kits: also the backend's.
    await page.goto('/brand-kits');
    await settle(page);
    const kits = await api.brandKits();
    expect(kits.length, 'el usuario de prueba tiene al menos un brand kit en el backend').toBeGreaterThan(0);
    expect(answersOf(seen, 'GET', '/api/v1/brand-kits/').at(-1)).toMatchObject({ status: 200, mock: null });
    for (const kit of kits.slice(0, 3)) await expect(page.getByRole('article', { name: `Brand kit ${kit.name}` })).toBeVisible();
    await expect(page.getByRole('article', { name: /^Brand kit / })).toHaveCount(kits.length);

    // Billing: the wallet and the subscription are the backend's too.
    await page.goto('/uso');
    await settle(page);
    expect(answersOf(seen, 'GET', '/api/v1/wallet/').at(-1)).toMatchObject({ status: 200, mock: null });
    expect(answersOf(seen, 'GET', '/api/v1/subscription/').at(-1)).toMatchObject({ status: 200, mock: null });
    await expect(page.getByText('Saldo disponible')).toBeVisible();

    // Social accounts exist since gap 10: with the default routing Redes is the backend's too, for the same
    // workspace (a workspace without its profile at the provider answers its three networks disconnected, without
    // calling the provider). With the demo's list a mock answers, for that same real workspace.
    await page.goto('/ajustes/redes');
    await settle(page);
    expect(answersOf(seen, 'GET', '/api/v1/social-accounts/').at(-1)).toMatchObject({
      status: 200, mock: side('social.accounts'), workspaceHeader: active?.id,
    });

    // With /me real there is no bridge: a workspace can be created (it would be the backend's).
    await page.getByRole('button', { name: /Cambiar de workspace/ }).click();
    const create = page.getByRole('menuitem', { name: /Crear workspace/ });
    await expect(create).toBeEnabled();
    await expect(create).not.toContainText('No disponible en modo híbrido');
    await page.keyboard.press('Escape');

    // Every request that names a workspace names the real one, real or mocked.
    const real = seen.filter((item) => item.mock === null);
    expect(real.length).toBeGreaterThan(2);
    // A list that mocks something (the demo's: `social`) was really answered by a mock, not only "not by the backend".
    if (side('social.accounts') !== null) expect(seen.filter((item) => item.mock === 'social.accounts' && item.status === 200).length).toBeGreaterThan(0);
    const named = seen.filter((item) => item.workspaceHeader !== undefined);
    expect(named.length).toBeGreaterThan(0);
    expect(named.filter((item) => item.workspaceHeader !== active?.id)).toEqual([]);
    expect(seen.filter((item) => item.status >= 400)).toEqual([]);
    expectClean(problems, 'el recorrido híbrido');
  });

  test('un brand kit creado en la app queda guardado en el backend real', async ({ page, request }) => {
    const api = await backend(request);
    const name = `Kit híbrido ${Date.now().toString(36)}`;
    const problems = watch(page, { hybrid });
    const seen = record(page);
    await signIn(page);
    await page.goto('/brand-kits/nuevo');
    await settle(page);
    await page.getByLabel('Nombre').fill(name);
    await page.getByRole('button', { name: 'Crear brand kit' }).click();
    await expect(page.getByText(`Se creó «${name}»`)).toBeVisible();
    await expect(page).toHaveURL(/\/brand-kits\/[0-9a-f-]{36}$/);
    expect(answersOf(seen, 'POST', '/api/v1/brand-kits/')).toMatchObject([{ status: 201, mock: null }]);

    const created = (await api.brandKits()).find((kit) => kit.name === name);
    expect(created, 'el kit existe en el backend').toBeDefined();
    expect(page.url()).toContain(created?.id ?? 'sin-id');
    // Left as it was found.
    const removed = await request.delete(`${HYBRID_API_URL}/api/v1/brand-kits/${created?.id}/`, { headers: api.headers });
    expect(removed.status()).toBe(204);
    expectClean(problems, 'crear un brand kit en híbrido');
  });

  test('un borrador de un clip real se crea del lado que dice el ruteo, sin llamar a ninguna red', async ({ page, request }) => {
    const api = await backend(request);
    const workspace = (await api.me()).active_workspace_id ?? '';
    // A rendered clip: only those can be published. Without one the test fails: a 400 «todavía no está
    // renderizado» creates no draft and would prove nothing.
    const clip = (await api.projects()).flatMap((project) => project.clips).find((item) => item.status === 'completed' || item.status === 'published');
    expect(clip, 'el usuario de prueba tiene al menos un clip renderizado en el backend (seed_demo --with-projects)').toBeDefined();
    await signIn(page);
    // `social.createPost` exists: with the default routing the backend answers it; with the demo's list a mock
    // does, on a stand-in of the real clip. Either way a draft publishes nothing and asks for no connected account.
    const created = await page.evaluate(
      async ({ url, id, workspace }) => {
        const { access } = JSON.parse(window.localStorage.getItem('oc.auth') ?? '{}') as { access: string };
        const response = await fetch(`${url}/api/v1/scheduled-posts/`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${access}`, 'Content-Type': 'application/json', 'X-Workspace-Id': workspace },
          body: JSON.stringify({ video_clip: id, platform: 'YOUTUBE_SHORTS', draft: true }),
        });
        return { status: response.status, mock: response.headers.get('x-oc-mock'), body: (await response.json()) as { id?: string; status?: string; video_clip?: string[] } };
      },
      { url: HYBRID_API_URL, id: clip?.id ?? '', workspace },
    );
    expect(created, JSON.stringify(created.body)).toMatchObject({ status: 201, mock: side('social.createPost'), body: { status: 'DRAFT' } });
    expect(created.body.id).toBeTruthy();
    // Left as it was found, by the same side that created it (the page's request follows the same routing).
    const removed = await page.evaluate(
      async ({ url, id, workspace }) => {
        const { access } = JSON.parse(window.localStorage.getItem('oc.auth') ?? '{}') as { access: string };
        const response = await fetch(`${url}/api/v1/scheduled-posts/${id}/cancel/`, { method: 'POST', headers: { Authorization: `Bearer ${access}`, 'X-Workspace-Id': workspace } });
        return { status: response.status, mock: response.headers.get('x-oc-mock') };
      },
      { url: HYBRID_API_URL, id: created.body.id ?? '', workspace },
    );
    expect(removed).toEqual({ status: 204, mock: side('social.cancelPost') });
  });

  test('el panel muestra el origen de cada dominio y permite cambiarlo en este navegador', async ({ page, request }) => {
    const api = await backend(request);
    const kits = await api.brandKits();
    expect(kits.length, 'el usuario de prueba tiene al menos un brand kit en el backend').toBeGreaterThan(0);
    const seen = record(page);
    await signIn(page);
    await page.getByRole('button', { name: /Híbrido: \d+ de 10 dominios con backend real/ }).click();
    const panel = page.getByRole('region', { name: 'Datos de prueba' });
    const domain = (name: string) => panel.locator(`li[data-domain="${name}"]`);
    await expect(domain('auth')).toHaveAttribute('data-route', 'real');
    await expect(domain('auth').getByRole('button', { name: 'Mock' })).toBeDisabled();
    // Which endpoints exist is the contract's business: here only that nothing but auth is forced.
    // Since gap 10 every social endpoint exists (the accounts too): with the default routing the domain goes to
    // the backend. The panel shows what this build's list says, domain by domain.
    for (const name of ['social', 'projects', 'brandKits', 'billing']) await expect(domain(name)).toHaveAttribute('data-route', domainRoute(name));
    // Scenarios about the mocked session are off, with the reason.
    await expect(panel.getByRole('button', { name: /Rol Lector/ })).toBeDisabled();
    await expect(panel.getByText(/Solo en modo mock: en híbrido la sesión/).first()).toBeVisible();

    // Brand kits to the mocks: after the reload the list is the mocked one (empty for this workspace).
    await Promise.all([page.waitForEvent('load'), domain('brandKits').getByRole('button', { name: 'Mock' }).click()]);
    await page.goto('/brand-kits');
    await settle(page);
    expect(answersOf(seen, 'GET', '/api/v1/brand-kits/').at(-1)).toMatchObject({ status: 200, mock: 'brandKits.list' });
    await expect(page.getByRole('article', { name: /^Brand kit / })).toHaveCount(0);

    // Back to the env: the backend's kits again.
    await page.getByRole('button', { name: /Híbrido/ }).click();
    await expect(domain('brandKits')).toHaveAttribute('data-route', 'mock');
    await Promise.all([page.waitForEvent('load'), panel.getByRole('button', { name: 'Volver a lo que dice el env' }).click()]);
    await settle(page);
    await expect(domain('brandKits')).toHaveAttribute('data-route', domainRoute('brandKits'));
    expect(answersOf(seen, 'GET', '/api/v1/brand-kits/').at(-1)).toMatchObject({ status: 200, mock: side('brandKits.list') });
    await expect(page.getByRole('article', { name: /^Brand kit / })).toHaveCount(kits.length);
  });

  test('con el backend caído se ven los estados normales de error, y lo simulado sigue andando', async ({ page, context }) => {
    await signIn(page);
    const seen = record(page);
    // Something has to be mocked for "lo simulado" to mean anything. The demo's list mocks `social`; with the
    // default routing nothing is, so the domain is switched in this browser, as the dev panel does (applied on load).
    if (side('social.accounts') === null) await page.evaluate((key) => window.localStorage.setItem(key, JSON.stringify({ social: 'mock' })), ROUTE_OVERRIDES_KEY);
    const consoleErrors: string[] = [];
    page.on('console', (message) => {
      if (message.type() === 'error') consoleErrors.push(message.text());
    });
    page.on('pageerror', (error) => consoleErrors.push(`pageerror: ${error.message}`));
    // The backend stops answering (the requests the worker lets through are cut at the network).
    await context.route(`${HYBRID_API_URL}/api/v1/projects/**`, (route) => route.abort('connectionrefused'));
    await page.goto('/proyectos');
    const alert = page.getByRole('alert').filter({ hasText: 'No pudimos conectar' });
    await expect(alert).toBeVisible();
    await expect(alert.getByRole('button', { name: 'Reintentar' })).toBeVisible();
    // Nothing of MSW in the page: only the browser's own note about the failed request.
    expect(consoleErrors.filter((text) => /MSW|msw/.test(text))).toEqual([]);
    await expect(page.getByRole('button', { name: /Cambiar de workspace/ })).toBeVisible();
    // The mocked part still answers, and it is a mock that answers: Redes gets its accounts with `X-OC-Mock`.
    await page.goto('/ajustes/redes');
    await settle(page);
    await expect.poll(() => answersOf(seen, 'GET', '/api/v1/social-accounts/').at(-1), { message: 'las cuentas de redes las responde un mock' }).toMatchObject({ status: 200, mock: 'social.accounts' });
    await expect(page.getByRole('alert').filter({ hasText: 'No pudimos conectar' })).toHaveCount(0);
    await page.goto('/proyectos');
    await expect(alert).toBeVisible();

    // The backend is back: Reintentar loads the list.
    await context.unroute(`${HYBRID_API_URL}/api/v1/projects/**`);
    await alert.getByRole('button', { name: 'Reintentar' }).click();
    await expect(alert).toBeHidden();
  });
});
