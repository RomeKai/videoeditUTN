import { expect, test, type Page } from '@playwright/test';
import { EXAMPLE_IDS } from '../src/dev/screens';
import { expectClean, settle, useScenario, watch } from './helpers';

const CLIP = EXAMPLE_IDS.clip;
const SECOND_CLIP = '00000008-0000-4000-8000-0000000001f7';

test.describe('E1 · Publicar y E2 · Publicaciones', () => {
  test('publicar un clip ahora: elegir la privacidad de TikTok, publicar y verlo en cola', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto(`/publicaciones?vista=lista&publicar=${CLIP}`);
    const panel = page.getByRole('dialog', { name: 'Publicar clip' });
    await expect(panel.getByRole('heading', { name: 'Redes' })).toBeVisible();
    await expect(panel.getByRole('checkbox', { name: 'Publicar en TikTok' })).toBeChecked();
    await expect(panel.getByRole('checkbox', { name: 'Publicar en Instagram Reels' })).toBeChecked();
    await expect(panel.getByText('Sin conectar')).toBeVisible();

    const publish = panel.getByRole('region', { name: 'Acciones' }).getByRole('button', { name: 'Publicar' });
    await expect(publish).toBeDisabled();
    await panel.getByRole('button', { name: 'Elegí la privacidad de TikTok' }).click();
    await expect(panel.getByLabel('Quién puede ver este video')).toBeFocused();
    await panel.getByLabel('Quién puede ver este video').selectOption({ label: 'Todos' });
    await expect(panel.getByRole('tab', { name: /TikTok/ })).toContainText('Listo');

    // The project asked for SEO: the text arrives by itself, marked as suggested by the AI. This clip already
    // went out on TikTok, so its AI text is reused instead of asked for again (like the backend).
    await expect(panel.getByText('Sugerido por IA')).toBeVisible({ timeout: 15_000 });
    await expect(panel.getByLabel('Caption')).toHaveValue(/^Subimos a 3\.000 metros/);

    await publish.click();
    await expect(page.getByText(/se está publicando en TikTok e Instagram/)).toBeVisible();
    await expect(panel).toBeHidden();
    await expect(page).toHaveURL(/\/publicaciones\?vista=lista$/);
    // Both publications are in the list, on their way out; the drafts used for the text are gone.
    await expect(page.getByRole('button', { name: /Borradores/ })).toContainText('1');
    await expect(page.getByRole('row').filter({ hasText: /En cola|Publicando/ })).not.toHaveCount(0);
    expectClean(problems, 'publicar ahora');
  });

  test('programar dos clips, uno por día', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto(`/publicaciones?publicar=${CLIP},${SECOND_CLIP}`);
    const panel = page.getByRole('dialog', { name: 'Publicar 2 clips' });
    await expect(panel.getByText('2 clips seleccionados')).toBeVisible();
    await panel.getByRole('group', { name: 'Cuándo publicar' }).getByRole('button', { name: 'Programar' }).click();
    await expect(panel.getByRole('button', { name: 'Uno por día' })).toHaveAttribute('aria-pressed', 'true');
    await expect(panel.getByRole('list', { name: 'Orden y fecha de cada clip' }).getByRole('listitem')).toHaveCount(2);
    await expect(panel.getByText(/Zona horaria:/)).toBeVisible();
    await expect(panel.getByText('2 clips × 2 redes = 4 publicaciones')).toBeVisible();

    await panel.getByLabel('Quién puede ver estos videos').selectOption({ label: 'Solo yo' });
    // As soon as the button lets it: it waits by itself while the drafts of the open tab are on their way.
    await panel.getByRole('region', { name: 'Acciones' }).getByRole('button', { name: 'Programar' }).click();
    await expect(page.getByText('4 publicaciones programadas en TikTok e Instagram')).toBeVisible({ timeout: 20_000 });
    await expect(panel).toBeHidden();
    expectClean(problems, 'programar varios');
  });

  test('programar dos clips con la API lenta: el botón espera el texto sugerido y un solo toque programa todo', async ({ page }) => {
    // The helper drafts (the ones that bring the AI text) are held until the test lets them through: a busy
    // machine or a slow backend, without depending on the clock. The first clip's draft comes back with its text
    // (reused): pressed before it showed, «Programar» only answered «press again» with a toast that goes away.
    await page.addInitScript(() => {
      const gate = window as unknown as { __draftsAsked: number; __releaseDrafts: () => void };
      const released = new Promise<void>((resolve) => (gate.__releaseDrafts = resolve));
      gate.__draftsAsked = 0;
      const send = window.fetch.bind(window);
      window.fetch = async (input, init) => {
        const request = new Request(input, init);
        if (request.method === 'POST' && new URL(request.url).pathname === '/api/v1/scheduled-posts/') {
          const body = (await request.clone().json().catch(() => null)) as { draft?: boolean } | null;
          if (body?.draft) {
            gate.__draftsAsked += 1;
            await released;
          }
        }
        return send(request);
      };
    });
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto(`/publicaciones?publicar=${CLIP},${SECOND_CLIP}`);
    const panel = page.getByRole('dialog', { name: 'Publicar 2 clips' });
    await panel.getByRole('group', { name: 'Cuándo publicar' }).getByRole('button', { name: 'Programar' }).click();
    await panel.getByLabel('Quién puede ver estos videos').selectOption({ label: 'Solo yo' });
    await expect(panel.getByText('4 de 4 requisitos · listo para publicar')).toBeVisible();
    await page.waitForFunction(() => (window as unknown as { __draftsAsked: number }).__draftsAsked > 0);

    // Everything TikTok asks for is there, and the button still waits: the suggested text is about to show.
    const schedule = panel.getByRole('region', { name: 'Acciones' }).getByRole('button', { name: 'Programar' });
    await expect(schedule).toBeDisabled();
    await expect(panel.getByText('Preparando el texto sugerido…')).toBeVisible();
    await expect(panel.getByText('Sugerido por IA')).toHaveCount(0);

    await page.evaluate(() => (window as unknown as { __releaseDrafts: () => void }).__releaseDrafts());
    await expect(panel.getByText(/^Subimos a 3\.000 metros/).first()).toBeVisible();
    await expect(panel.getByText('Preparando el texto sugerido…')).toBeHidden();
    await schedule.click();
    await expect(page.getByText('4 publicaciones programadas en TikTok e Instagram')).toBeVisible({ timeout: 20_000 });
    // One press was enough: nobody was told to press again.
    await expect(page.getByText(/Llegó el texto sugerido/)).toHaveCount(0);
    await expect(panel).toBeHidden();
    expectClean(problems, 'programar varios con la API lenta');
  });

  test('cerrar el panel sin publicar deja todo como estaba', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto(`/publicaciones?vista=lista&publicar=${CLIP}`);
    const panel = page.getByRole('dialog', { name: 'Publicar clip' });
    await expect(panel.getByText('Sugerido por IA')).toBeVisible({ timeout: 15_000 });
    await panel.getByRole('button', { name: 'Cancelar' }).click();
    await expect(panel).toBeHidden();
    await expect(page).toHaveURL(/\/publicaciones\?vista=lista$/);
    await expect(page.getByRole('button', { name: /Borradores/ })).toContainText('1');
    await expect(page.getByRole('button', { name: /^Todas/ })).toContainText('8');
    expectClean(problems, 'cerrar el panel');
  });

  test('plan Gratis: una red por publicación y «Programar» con candado', async ({ page }) => {
    await useScenario(page, 'plan-gratis');
    const problems = watch(page);
    await page.goto(`/brand-kits?publicar=${CLIP}`);
    const panel = page.getByRole('dialog', { name: 'Publicar clip' });
    await expect(panel.getByText('Tu plan permite una red por publicación')).toBeVisible();
    await panel.getByRole('checkbox', { name: 'Publicar en Instagram Reels' }).check();
    await expect(panel.getByRole('checkbox', { name: 'Publicar en TikTok' })).not.toBeChecked();
    await expect(panel.getByRole('group', { name: 'Cuándo publicar' }).getByRole('button', { name: 'Programar' })).toHaveAttribute('aria-disabled', 'true');
    await expect(panel.getByRole('region', { name: 'Acciones' }).getByRole('button', { name: 'Publicar' })).toBeEnabled();
    expectClean(problems, 'publicar con plan Gratis');
  });

  test('lista: reintentar la que falló, reprogramar y cancelar', async ({ page }) => {
    // The seed is relative to "now" and «Reintentar» moves the failed post to "now", so a time written here by hand
    // is, at some minute of the day, the time of another row (or the one the post already has). The clock is fixed,
    // and the new time is half an hour past it: the rows are at "now", 4 minutes later or 1 minute earlier, whole
    // hours apart, so no row has that minute. `E2E_NOW=2026-11-25T07:45:00Z` moves the clock: it holds at any time.
    await page.clock.setFixedTime(process.env.E2E_NOW ? new Date(process.env.E2E_NOW) : new Date(2026, 10, 25, 10, 0, 0));
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto('/publicaciones?vista=lista');
    await settle(page);
    // In the browser: its clock and its time zone are the ones the list is drawn with.
    const time = await page.evaluate(() => {
      const date = new Date(Date.now() + 30 * 60_000);
      return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
    });
    const atThatTime = page.getByRole('row').filter({ has: page.getByRole('cell', { name: time, exact: true }) });
    await expect(page.getByText(/no salió en TikTok/)).toBeVisible();
    await expect(atThatTime).toHaveCount(0);
    // The failed one, by its name: with the clock fixed the one «Publicando» counts as stuck and offers «Reintentar» too.
    await page.getByRole('table').getByRole('button', { name: 'Reintentar «El formato que sí funcionó» en TikTok' }).click();
    await expect(page.getByText(/^Reintentando «/)).toBeVisible();
    await expect(page.getByText(/no salió en TikTok/)).toBeHidden();

    await page.getByRole('table').getByRole('button', { name: /^Reprogramar/ }).first().click();
    const detail = page.getByRole('complementary', { name: 'Detalle de la publicación' });
    await expect(detail.getByRole('form', { name: 'Editar la publicación' })).toBeVisible();
    await detail.getByLabel('Hora').fill(time);
    await detail.getByRole('button', { name: 'Guardar' }).click();
    await expect(page.getByText(new RegExp(`^Reprogramada para el .*${time}$`))).toBeVisible();
    await expect(atThatTime).toHaveCount(1);

    await detail.getByRole('button', { name: 'Cancelar publicación' }).click();
    await page.getByRole('alertdialog').getByRole('button', { name: 'Cancelar publicación' }).click();
    await expect(page.getByText('Publicación cancelada')).toBeVisible();
    await expect(atThatTime).toHaveCount(0);
    await expect(detail).toBeHidden();
    expectClean(problems, 'lista de publicaciones');
  });

  test('una falla «Sin confirmar»: cada «Reintentar» pregunta antes, y solo «Reintentar igual» la manda (revisión de #211)', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    const retries: string[] = [];
    page.on('request', (request) => {
      if (/\/scheduled-posts\/[^/]+\/retry\/$/.test(new URL(request.url()).pathname)) retries.push(request.url());
    });
    await page.goto('/publicaciones?vista=lista');
    await settle(page);
    // The failure of the seed becomes one whose outcome nobody knows: the network did not answer in time.
    await page.evaluate(() => {
      const db = JSON.parse(window.localStorage.getItem('oc.mock.db') ?? '{}') as { posts: Array<{ status: string; error_code: string | null }> };
      for (const post of db.posts) if (post.status === 'FAILED') post.error_code = 'outcome_unknown';
      window.localStorage.setItem('oc.mock.db', JSON.stringify(db));
    });
    await page.reload();
    await settle(page);
    const table = page.getByRole('table');
    await expect(table.getByText('Sin confirmar')).toBeVisible();
    await expect(table.getByText('Error', { exact: true })).toHaveCount(0);
    const confirm = page.getByRole('alertdialog');

    // The banner's «Reintentar»: it asks, the focus is on the way back, and Escape sends nothing.
    await page.getByRole('button', { name: 'Reintentar', exact: true }).first().click();
    await expect(confirm).toBeVisible();
    await expect(confirm).toContainText('Puede que ya haya salido. Revisá TikTok antes: reintentar la publica de nuevo.');
    await expect(confirm.getByRole('button', { name: 'Volver' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(confirm).toBeHidden();

    // The row's, with the keyboard: Enter opens the question, and Enter again (on «Volver») is not a yes.
    const rowRetry = table.getByRole('button', { name: /^Reintentar «/ }).first();
    await rowRetry.focus();
    await page.keyboard.press('Enter');
    await expect(confirm).toBeVisible();
    await page.keyboard.press('Enter');
    await expect(confirm).toBeHidden();
    // A double click is never a question and its «yes»: the second click falls on the dialog's way back, or outside it.
    await rowRetry.dblclick();
    await page.keyboard.press('Escape');
    await expect(confirm).toBeHidden();
    expect(retries).toEqual([]);

    // The detail's: it says it may be out, asks too, and «Reintentar igual» sends it once.
    await page.getByRole('button', { name: 'Ver detalle' }).first().click();
    const detail = page.getByRole('complementary', { name: 'Detalle de la publicación' });
    await expect(detail.getByText('Puede que el clip se haya publicado igual.')).toBeVisible();
    await detail.getByRole('button', { name: 'Reintentar', exact: true }).click();
    await expect(confirm).toBeVisible();
    expect(retries).toEqual([]);
    await confirm.getByRole('button', { name: 'Reintentar igual' }).click();
    await expect(page.getByText(/^Reintentando «/)).toBeVisible();
    expect(retries).toHaveLength(1);
    expectClean(problems, 'confirmar antes de reintentar');
  });

  test('una falla «Sin confirmar» en la semana y en el mes: la ficha no es de error y su «Reintentar» también pregunta (revisión de #211)', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    let retries = 0;
    page.on('request', (request) => {
      if (/\/scheduled-posts\/[^/]+\/retry\/$/.test(new URL(request.url()).pathname)) retries += 1;
    });
    await page.goto('/publicaciones?vista=lista');
    await settle(page);
    const day = await page.evaluate(() => {
      const db = JSON.parse(window.localStorage.getItem('oc.mock.db') ?? '{}') as { posts: Array<{ status: string; error_code: string | null; publish_at: string }> };
      let at = '';
      for (const post of db.posts) {
        if (post.status !== 'FAILED') continue;
        post.error_code = 'outcome_unknown';
        at = post.publish_at;
      }
      window.localStorage.setItem('oc.mock.db', JSON.stringify(db));
      const date = new Date(at);
      return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
    });
    for (const vista of ['semana', 'mes']) {
      await page.goto(`/publicaciones?vista=${vista}&fecha=${day}`);
      await settle(page);
      const card = page.locator('[aria-label*="TikTok: Sin confirmar"]').first();
      await expect(card).toBeVisible();
      await expect(page.locator('[aria-label*="TikTok: Error"]')).toHaveCount(0);
      // The warning's glyph, not the error's.
      await expect(card.locator('[data-unconfirmed]')).toHaveCount(1);
      await card.click();
      const detail = page.getByLabel('Detalle de la publicación').first();
      await detail.getByRole('button', { name: 'Reintentar', exact: true }).click();
      const confirm = page.getByRole('alertdialog');
      await expect(confirm.getByRole('button', { name: 'Volver' })).toBeFocused();
      await page.keyboard.press('Escape');
      await expect(confirm).toBeHidden();
    }
    expect(retries).toBe(0);
    expectClean(problems, 'sin confirmar en el calendario');
  });

  test('campana: «una publicación falló» abre el detalle de esa publicación', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto('/proyectos');
    await settle(page);
    await page.getByRole('button', { name: /Notificaciones/ }).click();
    const bell = page.getByRole('dialog', { name: 'Notificaciones' });
    await bell.getByRole('button', { name: /no se pudo publicar en TikTok/ }).click();
    await expect(page).toHaveURL(/\/publicaciones\?detalle=/);
    const detail = page.getByRole('dialog', { name: 'Detalle de la publicación' });
    await expect(detail).toBeVisible();
    await expect(detail.getByText('TikTok rechazó la publicación. Revisá el video y el texto, y reintentá.')).toBeVisible();
    expectClean(problems, 'Publicaciones desde la campana');
  });

  test('semana, mes y vacío', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto('/publicaciones');
    await settle(page);
    await expect(page.getByRole('grid', { name: /Publicaciones de la semana/ })).toBeVisible();
    await expect(page.getByText('Arrastrá una publicación programada')).toBeVisible();
    await page.getByRole('group', { name: 'Vista' }).getByRole('button', { name: 'Mes' }).click();
    await expect(page.getByRole('grid', { name: /^Publicaciones de [a-z]+ de \d{4}$/ })).toBeVisible();
    await expect(page.getByRole('gridcell').filter({ hasText: 'Hoy' })).toHaveCount(1);
    // Opening a card shows its detail in the side panel.
    await page.getByRole('grid').getByRole('button', { name: /TikTok: Error/ }).click();
    const detail = page.getByRole('dialog', { name: 'Detalle de la publicación' });
    await expect(detail.getByText('TikTok rechazó la publicación.', { exact: false })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(detail).toBeHidden();
    expectClean(problems, 'calendario');
  });

  test('sin publicaciones: «Todavía no programaste nada»', async ({ page }) => {
    await useScenario(page, 'workspace-vacio');
    const problems = watch(page);
    await page.goto('/publicaciones');
    await settle(page);
    await expect(page.getByRole('heading', { name: 'Todavía no programaste nada' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Ir a mis clips' })).toBeVisible();
    expectClean(problems, 'publicaciones vacío');
  });

  test('en el teléfono: la lista por día y el panel a pantalla completa', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto('/publicaciones');
    await settle(page);
    await expect(page.getByRole('group', { name: 'Vista' })).toHaveCount(0);
    await expect(page.getByLabel('Filtrar por estado')).toBeVisible();
    await expect(page.getByRole('heading', { level: 2 }).first()).toBeVisible();
    await page.getByRole('button', { name: /^Programar «/ }).click();
    const panel = page.getByRole('dialog', { name: 'Publicar clip' });
    await expect(panel.getByRole('heading', { name: 'Redes' })).toBeVisible();
    const box = await panel.boundingBox();
    expect(box?.width).toBe(390);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
    expectClean(problems, 'publicaciones en el teléfono');
  });
  // The panel has no route: it is mounted in the app layout, so it opens over whatever screen pushes the param.
  for (const [where, route] of [
    ['Clips', `/proyectos/${EXAMPLE_IDS.projectReady}/clips`],
    ['el editor de clip', `/proyectos/${EXAMPLE_IDS.projectReady}/clips/${CLIP}`],
    ['el resultado del video completo', `/proyectos/${EXAMPLE_IDS.projectSingleEdit}/resultado`],
  ] as const) {
    test(`el panel abre sobre ${where} y al cerrar deja la ruta sin el parámetro`, async ({ page }) => {
      await useScenario(page, 'estudio-norte');
      const problems = watch(page);
      await page.goto(`${route}?publicar=${CLIP}`);
      const panel = page.getByRole('dialog', { name: 'Publicar clip' });
      await expect(panel.getByRole('heading', { name: 'Redes' })).toBeVisible();
      await expect(panel.getByRole('checkbox', { name: 'Publicar en TikTok' })).toBeChecked();
      await panel.getByRole('button', { name: 'Cancelar' }).click();
      await expect(panel).toBeHidden();
      await expect(page).toHaveURL(new RegExp(`${route}$`));
      expectClean(problems, `publicar desde ${where}`);
    });
  }

  test('cuenta vencida: la red no se puede elegir y «Reconectar» abre el diálogo de conexión', async ({ page }) => {
    await useScenario(page, 'redes-vencidas');
    const problems = watch(page);
    await page.goto(`/publicaciones?vista=lista&publicar=${CLIP}`);
    const panel = page.getByRole('dialog', { name: 'Publicar clip' });
    await expect(panel.getByText('Vencida')).toBeVisible();
    await expect(panel.getByRole('checkbox', { name: /TikTok: reconectá la cuenta/ })).toBeDisabled();
    await expect(panel.getByText('Conectá una red para publicar')).toBeVisible();
    await expect(panel.getByRole('region', { name: 'Acciones' }).getByRole('button', { name: 'Publicar', exact: true })).toBeDisabled();
    await panel.getByRole('button', { name: /Reconectar TikTok/ }).click();
    await expect(page.getByRole('dialog', { name: 'Conectar TikTok' })).toBeVisible();
    expectClean(problems, 'cuenta vencida');
  });
  const THREE = [CLIP, '00000008-0000-4000-8000-0000000001f6', SECOND_CLIP];
  /** Client-side navigation, as a screen does when it opens the panel: a new history entry without reloading. */
  const push = (page: Page, url: string) => page.evaluate((to) => (window as unknown as { next: { router: { push: (href: string) => void } } }).next.router.push(to), url);
  const drafts = (page: Page) => page.getByRole('button', { name: /Borradores/ });

  test('cerrar un panel de varios clips apenas abre no deja borradores', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto(`/publicaciones?vista=lista&publicar=${THREE.join(',')}`);
    const panel = page.getByRole('dialog', { name: 'Publicar 3 clips' });
    await expect(panel.getByRole('heading', { name: 'Redes' })).toBeVisible();
    // The helper drafts are still being created, one by one.
    await panel.getByRole('button', { name: 'Cancelar' }).click();
    await expect(panel).toBeHidden();
    await page.waitForTimeout(2500);
    await page.reload();
    await settle(page);
    await expect(drafts(page)).toContainText('1');
    await expect(page.getByRole('button', { name: /^Todas/ })).toContainText('8');
    expectClean(problems, 'cerrar enseguida');
  });

  test('irse con Atrás descarta los borradores, y cerrar un panel abierto desde una pantalla no deja una entrada de más', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto('/brand-kits');
    await settle(page);
    await push(page, '/publicaciones?vista=lista');
    await expect(page.getByRole('heading', { level: 1, name: 'Publicaciones' })).toBeVisible();
    await settle(page);
    await push(page, `/publicaciones?vista=lista&publicar=${CLIP}`);
    const panel = page.getByRole('dialog', { name: 'Publicar clip' });
    await expect(panel.getByText('Sugerido por IA')).toBeVisible({ timeout: 15_000 });

    // Back: the panel goes away without its own close().
    await page.goBack();
    await expect(panel).toBeHidden();
    await expect(page).toHaveURL(/\/publicaciones\?vista=lista$/);
    await page.waitForTimeout(1500);
    await page.reload();
    await settle(page);
    await expect(drafts(page)).toContainText('1');

    // Opened by a push and closed with its button: Back then leaves Publicaciones, it does not show it twice.
    await push(page, '/publicaciones?vista=mes');
    await expect(page.getByRole('grid')).toBeVisible();
    await push(page, `/publicaciones?vista=mes&publicar=${CLIP}`);
    await expect(panel.getByRole('heading', { name: 'Redes' })).toBeVisible();
    await panel.getByRole('button', { name: 'Cancelar' }).click();
    await expect(panel).toBeHidden();
    await expect(page).toHaveURL(/\/publicaciones\?vista=mes$/);
    await page.goBack();
    await expect(page).toHaveURL(/\/publicaciones\?vista=lista$/);
    expectClean(problems, 'atrás');
  });

  test('recargar o salir de la página con el panel abierto: lo que quede se descarta al volver', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    await page.goto('/publicaciones?vista=lista');
    await settle(page);
    await expect(drafts(page)).toContainText('1');
    // A full page load with the panel, and a full page load away from it: no unmount to clean up in.
    await page.goto(`/publicaciones?vista=lista&publicar=${CLIP}`);
    const panel = page.getByRole('dialog', { name: 'Publicar clip' });
    await expect(panel.getByText('Sugerido por IA')).toBeVisible({ timeout: 15_000 });
    await page.goto('/publicaciones?vista=lista');
    await settle(page);
    await page.waitForTimeout(1500);
    await page.reload();
    await settle(page);
    await expect(drafts(page)).toContainText('1');

    // Reloading with the panel open keeps working with the same draft, and closing discards it.
    await page.goto(`/publicaciones?vista=lista&publicar=${CLIP}`);
    await expect(panel.getByText('Sugerido por IA')).toBeVisible({ timeout: 15_000 });
    await page.reload();
    await expect(panel.getByText('Sugerido por IA')).toBeVisible({ timeout: 15_000 });
    await panel.getByRole('button', { name: 'Cancelar' }).click();
    await expect(panel).toBeHidden();
    await page.waitForTimeout(1500);
    await page.reload();
    await settle(page);
    await expect(drafts(page)).toContainText('1');
  });

  test('cambiar de workspace con el panel abierto: el panel se va, su borrador se descarta en su workspace y Proyectos carga el otro', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    // A link that opens the panel over Proyectos: the switch lands on this same page, without the panel.
    await page.goto(`/proyectos?publicar=${CLIP}`);
    const panel = page.getByRole('dialog', { name: 'Publicar clip' });
    await expect(panel.getByText('Sugerido por IA')).toBeVisible({ timeout: 15_000 });
    expect(await page.evaluate(() => window.localStorage.getItem('oc.publicar.borradores'))).not.toBeNull();
    const cancelled: Array<string | null> = [];
    page.on('request', (request) => {
      if (/\/scheduled-posts\/[^/]+\/cancel\/$/.test(new URL(request.url()).pathname)) cancelled.push(request.headers()['x-workspace-id'] ?? null);
    });
    const before = await page.evaluate(() => window.localStorage.getItem('oc.workspace'));

    await page.keyboard.press('Control+k');
    await page.getByRole('combobox', { name: 'Buscar o ejecutar un comando' }).fill('Cambiar a');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('button', { name: /Cambiar de workspace/ })).not.toHaveAccessibleName(/Actual: Estudio Norte/);
    await expect(page).toHaveURL(/\/proyectos$/);
    await expect(panel).toBeHidden();
    await expect(page.getByText('No encontramos el clip')).toHaveCount(0);
    await settle(page);
    // The draft was cancelled where it lives, so nothing is left behind (and nothing answered 404).
    expect(cancelled).toEqual([before]);
    await expect.poll(() => page.evaluate(() => window.localStorage.getItem('oc.publicar.borradores'))).toBeNull();
    expectClean(problems, 'cambio de workspace con el panel abierto');
  });

  test('los borradores no se dibujan en el calendario, y «Programar» abre el panel con su red', async ({ page }) => {
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto('/publicaciones?vista=mes');
    await settle(page);
    await expect(page.getByRole('grid').getByRole('button', { name: /Programado/ }).first()).toBeVisible();
    await expect(page.getByRole('grid').getByRole('button', { name: /Borrador/ })).toHaveCount(0);
    await page.getByRole('group', { name: 'Vista' }).getByRole('button', { name: 'Lista' }).click();
    await page.getByRole('button', { name: /^Programar «.*» en Instagram$/ }).click();
    const panel = page.getByRole('dialog', { name: 'Publicar clip' });
    await expect(panel.getByRole('checkbox', { name: 'Publicar en Instagram Reels' })).toBeChecked();
    await expect(panel.getByRole('checkbox', { name: 'Publicar en TikTok' })).not.toBeChecked();
    await panel.getByRole('button', { name: 'Cancelar' }).click();
    await expect(page).toHaveURL(/\/publicaciones\?vista=lista$/);
    // The user's own draft is not a helper draft: it is still there.
    await expect(drafts(page)).toContainText('1');
    expectClean(problems, 'borradores');
  });

  test('mes: arrastrar una programada a otro día la reprograma, y a un día que ya pasó no', async ({ page }) => {
    // The seed is relative to "now": a fixed day keeps the scheduled card on Thursday 26 Nov 2026, 14:00.
    await page.clock.setFixedTime(new Date(2026, 10, 25, 10, 0, 0));
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    const patches: string[] = [];
    page.on('request', (request) => {
      if (request.method() === 'PATCH') patches.push(new URL(request.url()).pathname);
    });
    await page.goto('/publicaciones?vista=mes');
    await settle(page);
    const grid = page.getByRole('grid', { name: 'Publicaciones de noviembre de 2026' });
    await expect(page.getByText('Arrastrá una publicación programada para cambiarle el día.')).toBeVisible();
    const cells = grid.getByRole('gridcell');
    // The grid starts on Monday 26 Oct: 2 Nov is the 8th cell, 26 Nov the 32nd and 30 Nov the 36th.
    const [past, from, to] = [cells.nth(7), cells.nth(31), cells.nth(35)];
    await expect(to).toContainText('30');
    const card = from.locator('[draggable="true"]');
    await expect(card).toHaveCount(1);
    const name = (await card.getAttribute('aria-label')) ?? '';
    expect(name).toMatch(/^jue 26 nov, 14:00\. .*Programado/);

    // A day that already went by takes nothing (where the rehearsal's script dropped it).
    await card.dragTo(past);
    await expect(from.locator('[draggable="true"]')).toHaveCount(1);
    expect(patches).toEqual([]);

    await from.locator('[draggable="true"]').dragTo(to);
    await expect(page.getByText(/pasó al lun 30 nov, 14:00/)).toBeVisible();
    await expect(to.locator('[draggable="true"]')).toHaveAttribute('aria-label', /^lun 30 nov, 14:00\. /);
    await expect(from.locator('[draggable="true"]')).toHaveCount(0);
    expect(patches).toHaveLength(1);
    // It was written, not only drawn: the list says the same after a reload.
    await page.goto('/publicaciones?vista=lista');
    await settle(page);
    await expect(page.getByRole('rowheader', { name: /lun 30 nov/i })).toBeVisible();
    await expect(page.getByRole('rowheader', { name: /jue 26 nov/i })).toHaveCount(0);
    expectClean(problems, 'arrastrar en el mes');
  });

  test('lista: un nombre de cuenta largo se corta y no se encima con la hora', async ({ page }) => {
    const long = '@workspacedelbackendconunnombrelarguisimo';
    await useScenario(page, 'estudio-norte');
    const problems = watch(page);
    await page.goto('/publicaciones?vista=lista');
    await settle(page);
    // The connected accounts get a long name in the mocked database, and the list is read again.
    await page.evaluate((username) => {
      const db = JSON.parse(window.localStorage.getItem('oc.mock.db') ?? '{}') as { socialAccounts: Array<{ username: string | null }> };
      for (const account of db.socialAccounts) if (account.username) account.username = username;
      window.localStorage.setItem('oc.mock.db', JSON.stringify(db));
    }, long);
    await page.reload();
    await settle(page);
    const account = page.getByRole('table').getByTitle(long).first();
    await expect(account).toBeVisible();
    const row = page.getByRole('row').filter({ has: page.getByTitle(long) }).first();
    const [nameBox, networkCell, timeCell] = await Promise.all([account.boundingBox(), row.getByRole('cell').nth(1).boundingBox(), row.getByRole('cell').nth(2).boundingBox()]);
    if (!nameBox || !networkCell || !timeCell) throw new Error('la fila no está a la vista');
    // The name ends inside its own column, before the time starts, and is cut with an ellipsis.
    expect(nameBox.x + nameBox.width).toBeLessThanOrEqual(networkCell.x + networkCell.width);
    expect(nameBox.x + nameBox.width).toBeLessThanOrEqual(timeCell.x + 1);
    expect(await account.evaluate((node) => node.scrollWidth > node.clientWidth && getComputedStyle(node).textOverflow === 'ellipsis')).toBe(true);
    expectClean(problems, 'lista con un nombre de cuenta largo');
  });
});
