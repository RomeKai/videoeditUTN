import { describe, expect, it } from 'vitest';
import { LoginRequest, RegisterRequest, RegisterResponse } from './auth';
import { UserRef } from './common';
import { ALL_ENDPOINTS, CONTRACT } from './index';
import { Me, UpdateMeRequest } from './users';
import { InvitationPreview, InviteRequest, Member } from './workspaces';

describe('contrato', () => {
  it('no repite ids ni método + ruta', () => {
    const ids = ALL_ENDPOINTS.map((endpoint) => endpoint.id);
    expect(new Set(ids).size).toBe(ids.length);
    const routes = ALL_ENDPOINTS.map((endpoint) => `${endpoint.method} ${endpoint.path}`);
    expect(new Set(routes).size).toBe(routes.length);
  });

  it.each(ALL_ENDPOINTS.map((endpoint) => [endpoint.id, endpoint] as const))('%s está completo', (_id, endpoint) => {
    expect(endpoint.id).toMatch(/^[a-zA-Z]+\.[a-zA-Z]+$/);
    expect(endpoint.path).toMatch(/^\/api\/.*\/$/);
    expect(endpoint.summary.length).toBeGreaterThan(10);
    expect(endpoint.screens.length).toBeGreaterThan(0);
    if (endpoint.backend.status === 'exists' || endpoint.backend.status === 'partial') {
      // What exists cites the DRF view or serializer its field names were copied from.
      expect(endpoint.backend.source).toMatch(/back\//);
    } else {
      // What is proposed cites the gap of the map, or explains why it has none.
      expect(endpoint.backend.gap !== undefined || Boolean(endpoint.backend.note)).toBe(true);
    }
    if (endpoint.backend.status === 'partial') expect(endpoint.backend.note).toBeTruthy();
  });

  it('cubre los dominios que piden las pantallas', () => {
    expect(CONTRACT.map((group) => group.domain)).toEqual([
      'auth',
      'users',
      'workspaces',
      'billing',
      'projects',
      'clips',
      'brandKits',
      'social',
      'notifications',
      'system',
    ]);
  });
});

describe('emails que el backend acepta y zod no', () => {
  // Django's EmailValidator stores both; zod's `.email()` rejects them.
  const STORED = ['a#b@evil.com', 'ana@correo.xn--p1ai'];

  it.each(STORED)('una respuesta con «%s» no rompe Miembros, /me ni la invitación', (email) => {
    expect(Member.shape.email.safeParse(email).success).toBe(true);
    expect(Me.shape.email.safeParse(email).success).toBe(true);
    expect(Me.shape.pending_email.safeParse(email).success).toBe(true);
    expect(InvitationPreview.shape.email.safeParse(email).success).toBe(true);
    expect(RegisterResponse.shape.email.safeParse(email).success).toBe(true);
    expect(UserRef.shape.email.safeParse(email).success).toBe(true);
  });

  it('una respuesta sin email sigue siendo un error de contrato', () => {
    expect(Member.shape.email.safeParse('').success).toBe(false);
    expect(Me.shape.email.safeParse(null).success).toBe(false);
  });

  it('lo que la persona escribe se sigue revisando: los pedidos piden un email', () => {
    expect(LoginRequest.safeParse({ email: 'a#b@evil.com', password: 'x' }).success).toBe(false);
    expect(RegisterRequest.shape.email.safeParse('no es un email').success).toBe(false);
    expect(UpdateMeRequest.safeParse({ email: 'no es un email' }).success).toBe(false);
    expect(InviteRequest.safeParse({ emails: ['no es un email'], role: 'editor' }).success).toBe(false);
  });
});
