import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { resolveDevPanel } from './config';
import { ALL_ENDPOINTS } from './contracts';
import { domainOf, envRouteOf, parseRealList } from './routing';
import { unknownRealNames } from './routingTable';

/**
 * The demo's default `DEMO_API_REAL` (docker-compose.demo.yml) names some domains whole and others
 * endpoint by endpoint. A domain named endpoint by endpoint has to list every endpoint the backend
 * already has: one left out stays mocked, and the screen mixes a mock answer with real data (the
 * third rehearsal found «Seguir con» in Planes answered by the mock, `billing.cancelPending`).
 */
// Vitest runs from front/ (the jsdom environment gives import.meta.url an http scheme).
const repoFile = (path: string) => readFileSync(resolve(process.cwd(), '..', path), 'utf8');
const compose = repoFile('docker-compose.demo.yml');
const raw = /NEXT_PUBLIC_API_REAL:\s*\$\{DEMO_API_REAL:-([^}]*)\}/.exec(compose)?.[1];

/** Endpoints of a domain the demo names one by one that stay mocked on purpose, with the reason. */
const KEPT_MOCKED: Record<string, string> = {};

describe('DEMO_API_REAL de la demo', () => {
  it('se lee del compose y no nombra nada que no esté en el contrato', () => {
    expect(raw).toBeTruthy();
    expect(unknownRealNames(raw ?? '')).toEqual([]);
  });

  it('en un dominio nombrado endpoint por endpoint, están todos los que el backend ya tiene', () => {
    const list = parseRealList(raw);
    const named = new Set([...list.endpoints].map((id) => id.split('.')[0]));
    const missing = ALL_ENDPOINTS.filter((endpoint) => {
      const domain = domainOf(endpoint).toLowerCase();
      if (list.domains.has(domain) || !named.has(domain)) return false;
      if (endpoint.backend.status === 'proposed') return false;
      return !list.endpoints.has(endpoint.id.toLowerCase()) && !(endpoint.id in KEPT_MOCKED);
    }).map((endpoint) => endpoint.id);
    expect(missing).toEqual([]);
  });
});

/**
 * The cloud demo with an Ayrshare key (docker/cloud/instalar.sh): `DEMO_API_REAL` is the default list plus
 * what the installer adds for Redes and Publicar (`REDES_REALES`). The installer reads the default from
 * docker-compose.demo.yml, so there is one copy of it.
 */
describe('DEMO_API_REAL de la demo en la nube con redes reales', () => {
  const installer = repoFile('docker/cloud/instalar.sh');
  const added = /^REDES_REALES=([\w.,]+)$/m.exec(installer)?.[1];
  const withSocial = `${raw},${added}`;

  it('el instalador suma nombres del contrato a la lista por defecto', () => {
    expect(added).toBeTruthy();
    expect(unknownRealNames(withSocial)).toEqual([]);
  });

  it('manda al backend todos los endpoints de redes y publicaciones, y ninguno que el backend no tenga', () => {
    const social = ALL_ENDPOINTS.filter((endpoint) => domainOf(endpoint) === 'social');
    expect(social.length).toBeGreaterThan(0);
    expect(social.filter((endpoint) => envRouteOf(endpoint, 'hybrid', withSocial) !== 'real').map((endpoint) => endpoint.id)).toEqual([]);
    // The installer names the domain whole: a `proposed` endpoint would go to the backend and answer 404.
    // If this fails, name the existing ones one by one in REDES_REALES.
    expect(social.filter((endpoint) => endpoint.backend.status === 'proposed').map((endpoint) => endpoint.id)).toEqual([]);
  });

  it('no cambia quién responde el resto', () => {
    const others = ALL_ENDPOINTS.filter((endpoint) => domainOf(endpoint) !== 'social');
    const changed = others.filter((endpoint) => envRouteOf(endpoint, 'hybrid', withSocial) !== envRouteOf(endpoint, 'hybrid', raw ?? ''));
    expect(changed.map((endpoint) => endpoint.id)).toEqual([]);
  });

  it('sin la key, la lista por defecto deja redes y publicaciones en mocks', () => {
    const social = ALL_ENDPOINTS.filter((endpoint) => domainOf(endpoint) === 'social');
    expect(social.filter((endpoint) => envRouteOf(endpoint, 'hybrid', raw ?? '') !== 'mock').map((endpoint) => endpoint.id)).toEqual([]);
  });
});

describe('el botón del matraz (panel de datos de prueba)', () => {
  const buildArg = (file: string) => /^\s*NEXT_PUBLIC_DEV_PANEL:\s*"?([^"\n]*)"?\s*$/m.exec(repoFile(file))?.[1];

  it('la demo en la nube lo esconde y la demo local no', () => {
    expect(buildArg('docker-compose.cloud.yml')).toBe('false');
    expect(buildArg('docker-compose.demo.yml')).toBeUndefined();
  });

  it('la imagen de la web pasa el argumento al build', () => {
    const dockerfile = repoFile('front/Dockerfile');
    expect(dockerfile).toMatch(/^ARG NEXT_PUBLIC_DEV_PANEL=$/m);
    expect(dockerfile).toMatch(/NEXT_PUBLIC_DEV_PANEL=\$NEXT_PUBLIC_DEV_PANEL/);
    expect(repoFile('front/next.config.ts')).toContain('NEXT_PUBLIC_DEV_PANEL: process.env.NEXT_PUBLIC_DEV_PANEL');
  });

  it('se ve mientras corren los mocks, salvo con NEXT_PUBLIC_DEV_PANEL=false', () => {
    expect(resolveDevPanel(true, undefined)).toBe(true);
    expect(resolveDevPanel(true, '')).toBe(true);
    expect(resolveDevPanel(true, 'true')).toBe(true);
    expect(resolveDevPanel(true, 'false')).toBe(false);
    expect(resolveDevPanel(true, ' False ')).toBe(false);
    // Without mocks there is no panel, whatever the flag says.
    expect(resolveDevPanel(false, undefined)).toBe(false);
    expect(resolveDevPanel(false, 'true')).toBe(false);
  });
});
