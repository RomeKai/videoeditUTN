import { expect, test, type Page } from '@playwright/test';
import { EXAMPLE_IDS } from '../src/dev/screens';
import { expectClean, settle, useScenario as pickScenario, watch } from './helpers';

const CLIPS = `/proyectos/${EXAMPLE_IDS.projectReady}/clips`;

async function open(page: Page) {
  await pickScenario(page, 'estudio-norte');
  await page.goto(CLIPS);
  await expect(page.getByRole('navigation', { name: 'Secciones del proyecto' })).toBeVisible();
  await settle(page);
}

test.describe('Ver un clip renderizado en grande', () => {
  test('desde la tarjeta: se abre grande sin salirse de la ventana, va a pantalla completa y Escape lo cierra', async ({ page }) => {
    const problems = watch(page);
    await open(page);
    const card = page.getByRole('listitem').first();
    await card.hover();
    await card.getByRole('button', { name: /en grande$/ }).click();
    const dialog = page.getByRole('dialog', { name: /^Clip: / });
    await expect(dialog).toBeVisible();
    const player = dialog.getByRole('group', { name: /^Reproductor: / });
    await expect(player).toHaveAttribute('data-size', 'large');

    // A vertical clip: most of the height of the window, and the whole dialog inside it.
    const viewport = page.viewportSize();
    if (!viewport) throw new Error('sin ventana');
    const frame = await player.locator('> div').first().boundingBox();
    const box = await dialog.boundingBox();
    if (!frame || !box) throw new Error('sin medidas');
    expect(frame.height).toBeGreaterThan(viewport.height * 0.6);
    expect(frame.height).toBeLessThanOrEqual(viewport.height * 0.8 + 1);
    expect(frame.width / frame.height).toBeCloseTo(9 / 16, 1);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);

    await dialog.getByRole('button', { name: 'Pantalla completa' }).click();
    const leave = dialog.getByRole('button', { name: 'Salir de pantalla completa' });
    await expect(leave).toBeVisible();
    const full = await player.boundingBox();
    expect(full?.width).toBeGreaterThanOrEqual(viewport.width - 1);
    expect(full?.height).toBeGreaterThanOrEqual(viewport.height - 1);
    await leave.click();
    await expect(dialog.getByRole('button', { name: 'Pantalla completa' })).toBeVisible();

    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    // Focus goes back to the card it was opened from.
    await expect(card.getByRole('button', { name: /en grande$/ })).toBeFocused();
    expectClean(problems, 'Ver un clip en grande');
  });

  test('a 1280 de ancho la bandeja de la tarjeta entra entera: «Más acciones» no se corta', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await open(page);
    const card = page.getByRole('listitem').first();
    await card.hover();
    const more = card.getByRole('button', { name: /^Más acciones de «/ });
    await expect(more).toBeVisible();
    const inside = await card.boundingBox();
    const button = await more.boundingBox();
    if (!inside || !button) throw new Error('sin medidas');
    expect(button.x).toBeGreaterThanOrEqual(inside.x);
    expect(button.x + button.width).toBeLessThanOrEqual(inside.x + inside.width);
  });

  test('en el teléfono: tocar la miniatura lo abre a pantalla entera, sin scroll horizontal', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const problems = watch(page);
    await open(page);
    await page.getByRole('button', { name: /en grande$/ }).first().click();
    const dialog = page.getByRole('dialog', { name: /^Clip: / });
    await expect(dialog).toBeVisible();
    const box = await dialog.boundingBox();
    expect(box).toMatchObject({ x: 0, y: 0, width: 390, height: 844 });
    const frame = await dialog.getByRole('group', { name: /^Reproductor: / }).locator('> div').first().boundingBox();
    expect(frame?.height ?? 0).toBeGreaterThan(844 * 0.6);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await dialog.getByRole('button', { name: 'Cerrar' }).click();
    await expect(dialog).toBeHidden();
    expectClean(problems, 'Ver un clip en grande en el teléfono');
  });
});
