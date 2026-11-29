import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

/** The panel as the app mounts it (src/shell/Providers.tsx): no props, so the build's `DEV_PANEL` decides. */
async function mountWith(devPanel: boolean) {
  vi.resetModules();
  vi.doMock('@/api/config', async (original) => ({ ...(await original<typeof import('@/api/config')>()), DEV_PANEL: devPanel }));
  const { MockPanel } = await import('./MockPanel');
  return render(<MockPanel />);
}

afterEach(() => {
  vi.doUnmock('@/api/config');
  vi.resetModules();
});

describe('el botón del matraz, sin props', () => {
  it('se muestra cuando el build lo deja (DEV_PANEL)', async () => {
    await mountWith(true);
    expect(screen.getByRole('button', { name: /Mocks|Híbrido/ })).toBeInTheDocument();
  });

  it('no se renderiza cuando el build lo esconde (NEXT_PUBLIC_DEV_PANEL=false)', async () => {
    const { container } = await mountWith(false);
    expect(container).toBeEmptyDOMElement();
  });
});
