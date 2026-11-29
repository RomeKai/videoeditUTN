import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { VideoPlayer } from './VideoPlayer';

type WithFullscreen = { requestFullscreen?: unknown; webkitEnterFullscreen?: unknown };
const element = HTMLElement.prototype as unknown as WithFullscreen;
const video = HTMLVideoElement.prototype as unknown as WithFullscreen;

afterEach(() => {
  delete element.requestFullscreen;
  delete video.webkitEnterFullscreen;
  Object.defineProperty(document, 'fullscreenElement', { configurable: true, value: null });
  vi.restoreAllMocks();
});

describe('VideoPlayer · pantalla completa y tamaño grande', () => {
  it('sin `fullscreen` no hay botón', () => {
    render(<VideoPlayer label="Reproductor" duration={30} />);
    expect(screen.queryByRole('button', { name: 'Pantalla completa' })).toBeNull();
  });

  it('pide la pantalla completa del reproductor entero (con sus controles) y sale con el mismo botón', async () => {
    const user = userEvent.setup();
    const asked: Element[] = [];
    element.requestFullscreen = vi.fn(function (this: Element) {
      asked.push(this);
      return Promise.resolve();
    });
    const exit = vi.fn(() => Promise.resolve());
    Object.defineProperty(document, 'exitFullscreen', { configurable: true, value: exit });
    render(<VideoPlayer label="Reproductor" duration={30} fullscreen />);
    const player = screen.getByRole('group', { name: 'Reproductor' });
    await user.click(screen.getByRole('button', { name: 'Pantalla completa' }));
    expect(asked).toEqual([player]);
    // The browser says when it happened.
    Object.defineProperty(document, 'fullscreenElement', { configurable: true, value: player });
    act(() => void document.dispatchEvent(new Event('fullscreenchange')));
    const leave = screen.getByRole('button', { name: 'Salir de pantalla completa' });
    expect(leave).toHaveAttribute('aria-pressed', 'true');
    expect(player).toHaveClass('expanded');
    expect(player).not.toHaveClass('covering');
    await user.click(leave);
    expect(exit).toHaveBeenCalledTimes(1);
    // Escape in the browser's full screen never reaches the page: only the event tells.
    Object.defineProperty(document, 'fullscreenElement', { configurable: true, value: null });
    act(() => void document.dispatchEvent(new Event('fullscreenchange')));
    expect(screen.getByRole('button', { name: 'Pantalla completa' })).toHaveAttribute('aria-pressed', 'false');
    expect(player).not.toHaveClass('expanded');
  });

  it('sin la API de pantalla completa (o si el navegador la niega) el reproductor cubre la ventana, y Escape lo devuelve', async () => {
    const user = userEvent.setup();
    render(<VideoPlayer label="Reproductor" duration={30} fullscreen />);
    const player = screen.getByRole('group', { name: 'Reproductor' });
    await user.click(screen.getByRole('button', { name: 'Pantalla completa' }));
    expect(player).toHaveClass('expanded', 'covering');
    fireEvent.keyDown(screen.getByRole('button', { name: 'Salir de pantalla completa' }), { key: 'Escape' });
    expect(player).not.toHaveClass('covering');

    element.requestFullscreen = vi.fn(() => Promise.reject(new TypeError('not allowed')));
    await user.click(screen.getByRole('button', { name: 'Pantalla completa' }));
    expect(await screen.findByRole('button', { name: 'Salir de pantalla completa' })).toBeInTheDocument();
    expect(player).toHaveClass('covering');
  });

  it('en un iPhone (solo el video puede ir a pantalla completa) usa el reproductor del sistema', async () => {
    const user = userEvent.setup();
    const enter = vi.fn();
    video.webkitEnterFullscreen = enter;
    render(<VideoPlayer label="Reproductor" src="https://r2.example/clips/a.mp4" fullscreen />);
    await user.click(screen.getByRole('button', { name: 'Pantalla completa' }));
    expect(enter).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('group', { name: 'Reproductor' })).not.toHaveClass('covering');
  });

  it('`size="large"` marca el cuadro para que tome lo que deja la ventana según la proporción', () => {
    const { container } = render(<VideoPlayer label="Reproductor" src="https://r2.example/clips/a.mp4" ratio="9:16" size="large" />);
    expect(container.querySelector('video')?.parentElement).toHaveClass('large', 'r9x16');
    expect(screen.getByRole('group', { name: 'Reproductor' })).toHaveAttribute('data-size', 'large');
  });

  it('avisa una sola vez cuando el archivo no se puede reproducir, y nunca por un origen de ejemplo', () => {
    const onSourceError = vi.fn();
    const { container, rerender } = render(<VideoPlayer label="Reproductor" src="https://r2.example/clips/a.mp4?sig=1" onSourceError={onSourceError} />);
    // A newer signature of the same file already arrived: it is tried first, without telling anyone.
    rerender(<VideoPlayer label="Reproductor" src="https://r2.example/clips/a.mp4?sig=2" onSourceError={onSourceError} />);
    fireEvent.error(container.querySelector('video') as HTMLVideoElement);
    expect(onSourceError).not.toHaveBeenCalled();
    expect(container.querySelector('video')).toHaveAttribute('src', 'https://r2.example/clips/a.mp4?sig=2');
    fireEvent.error(container.querySelector('video') as HTMLVideoElement);
    expect(onSourceError).toHaveBeenCalledTimes(1);
    expect(container.querySelector('video')).toBeNull();

    rerender(<VideoPlayer label="Reproductor" src="mock://clips/a.mp4" onSourceError={onSourceError} />);
    expect(container.querySelector('video')).toBeNull();
    expect(onSourceError).toHaveBeenCalledTimes(1);
  });
});
