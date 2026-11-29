import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IconButton } from './Button';
import { Dialog } from './Dialog';
import { DropdownMenu } from './DropdownMenu';
import { Popover } from './Popover';
import { Tooltip } from './Tooltip';
import { placeAnchored } from './top-layer';

const viewport = { width: 1280, height: 800 };
const rect = (left: number, top: number, width = 28, height = 28) => ({ left, top, width, right: left + width, bottom: top + height });

describe('placeAnchored', () => {
  it('arriba y centrado sobre el ancla', () => {
    expect(placeAnchored(rect(600, 400), { width: 100, height: 28 }, viewport, { side: 'top', align: 'center' })).toEqual({ top: 366, left: 564 });
  });

  it('alineado al final: el borde derecho coincide con el del ancla', () => {
    expect(placeAnchored(rect(600, 400), { width: 200, height: 120 }, viewport, { side: 'bottom', align: 'end' })).toEqual({ top: 434, left: 428 });
  });

  it('si arriba no entra, pasa abajo; y al revés', () => {
    expect(placeAnchored(rect(600, 40), { width: 200, height: 120 }, viewport, { side: 'top', align: 'end' }).top).toBe(74);
    expect(placeAnchored(rect(600, 760), { width: 200, height: 120 }, viewport, { side: 'bottom', align: 'end' }).top).toBe(634);
  });

  it('nunca se sale de la ventana: ni por la derecha ni por la izquierda', () => {
    expect(placeAnchored(rect(1250, 400), { width: 240, height: 28 }, viewport, { side: 'top', align: 'center' }).left).toBe(1280 - 240 - 8);
    expect(placeAnchored(rect(4, 400), { width: 240, height: 120 }, viewport, { side: 'bottom', align: 'end' }).left).toBe(8);
  });
});

describe('tooltips y menús en la capa superior (no los recorta un overflow: hidden)', () => {
  const proto = HTMLElement.prototype as unknown as { showPopover?: () => void; hidePopover?: () => void };
  const showPopover = vi.fn();
  // jsdom has the browsers' rule that hides `[popover]` but not their `:popover-open`: this stands in for it.
  const shown = document.createElement('style');
  shown.textContent = '[popover] { display: block !important; }';

  beforeEach(() => {
    showPopover.mockClear();
    document.head.append(shown);
    proto.showPopover = showPopover;
    proto.hidePopover = vi.fn();
  });
  afterEach(() => {
    shown.remove();
    delete proto.showPopover;
    delete proto.hidePopover;
  });

  it('el tooltip de un botón dentro de una caja recortada se muestra como popover con posición fija', async () => {
    const user = userEvent.setup();
    render(
      <div style={{ overflow: 'hidden' }}>
        <Tooltip content="Editar «Introducción al diseño de sistemas»">
          <button type="button">Editar</button>
        </Tooltip>
      </div>,
    );
    await user.hover(screen.getByRole('button', { name: 'Editar' }));
    const tip = screen.getByRole('tooltip');
    expect(tip).toHaveAttribute('popover', 'manual');
    expect(showPopover).toHaveBeenCalledTimes(1);
    expect(showPopover.mock.contexts[0]).toBe(tip);
    expect(tip.style.top).toMatch(/px$/);
    expect(tip.style.left).toMatch(/px$/);
    // Still inside its trigger in the DOM: the focus trap of a dialog and aria-describedby keep working.
    expect(screen.getByRole('button', { name: 'Editar' })).toHaveAttribute('aria-describedby', tip.id);
  });

  it('el menú «…» se abre como popover, se puede elegir «Borrar» y se cierra con Escape y con un clic afuera', async () => {
    const user = userEvent.setup();
    const onDelete = vi.fn();
    render(
      <>
        <button type="button">Afuera</button>
        <div style={{ overflow: 'hidden' }}>
          <DropdownMenu
            ariaLabel="Más acciones"
            side="top"
            items={[
              { key: 'copy', label: 'Copiar enlace' },
              { key: 'delete', label: 'Borrar', danger: true, onSelect: onDelete },
            ]}
            trigger={(props) => <IconButton icon="more" label="Más acciones" {...props} />}
          />
        </div>
      </>,
    );
    const trigger = screen.getByRole('button', { name: 'Más acciones' });
    await user.click(trigger);
    const menu = screen.getByRole('menu');
    expect(menu).toHaveAttribute('popover', 'manual');
    expect(showPopover.mock.contexts).toContain(menu);
    expect(menu.style.top).toMatch(/px$/);
    expect(screen.getByRole('menuitem', { name: 'Copiar enlace' })).toHaveFocus();

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();

    await user.click(trigger);
    await user.click(screen.getByRole('button', { name: 'Afuera' }));
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();

    await user.click(trigger);
    await user.click(screen.getByRole('menuitem', { name: 'Borrar' }));
    expect(onDelete).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('un popover (panel) también: capa superior, foco adentro y Escape devuelve el foco', async () => {
    const user = userEvent.setup();
    render(
      <div style={{ overflow: 'auto' }}>
        <Popover ariaLabel="Detalle" trigger={(props) => <button type="button" {...props}>Ver</button>}>
          <button type="button">Adentro</button>
        </Popover>
      </div>,
    );
    await user.click(screen.getByRole('button', { name: 'Ver' }));
    const panel = screen.getByRole('dialog', { name: 'Detalle' });
    expect(panel).toHaveAttribute('popover', 'manual');
    expect(panel.style.left).toMatch(/px$/);
    expect(screen.getByRole('button', { name: 'Adentro' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: 'Detalle' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Ver' })).toHaveFocus();
  });

  it('un diálogo que se abre después lo tapa: el panel sale de la capa superior; un menú dentro del diálogo sí entra', async () => {
    const user = userEvent.setup();
    function Case() {
      const [expired, setExpired] = useState(false);
      return (
        <>
          <Popover ariaLabel="Notificaciones" trigger={(props) => <button type="button" {...props}>Campana</button>}>
            <button type="button" onClick={() => setExpired(true)}>
              Ver todas
            </button>
          </Popover>
          <Dialog open={expired} onClose={() => setExpired(false)} title="Tu sesión venció">
            <DropdownMenu ariaLabel="Opciones" items={[{ key: 'a', label: 'Uno' }]} trigger={(props) => <button type="button" {...props}>Opciones</button>} />
          </Dialog>
        </>
      );
    }
    render(<Case />);
    await user.click(screen.getByRole('button', { name: 'Campana' }));
    const panel = screen.getByRole('dialog', { name: 'Notificaciones' });
    expect(panel).toHaveAttribute('popover', 'manual');
    await user.click(screen.getByRole('button', { name: 'Ver todas' }));
    expect(screen.getByRole('dialog', { name: 'Tu sesión venció' })).toBeInTheDocument();
    expect(panel).not.toHaveAttribute('popover');
    expect(panel.style.top).toBe('');
    await user.click(screen.getByRole('button', { name: 'Opciones' }));
    expect(screen.getByRole('menu')).toHaveAttribute('popover', 'manual');
  });

  describe('cuando el disparador sale de la vista', () => {
    const real = HTMLElement.prototype.getBoundingClientRect;
    let anchorTop = 200;
    beforeEach(() => {
      anchorTop = 200;
      // The trigger (and the wrapper a tooltip measures) is a 28 px box at `anchorTop`; everything else has no layout (jsdom).
      HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
        const on = this.dataset.anchor !== undefined || (this.firstElementChild as HTMLElement | null)?.dataset.anchor !== undefined;
        const box = on ? { top: anchorTop, left: 300, width: 28, height: 28 } : { top: 0, left: 0, width: 0, height: 0 };
        return { ...box, x: box.left, y: box.top, right: box.left + box.width, bottom: box.top + box.height, toJSON: () => ({}) } as DOMRect;
      };
    });
    afterEach(() => {
      HTMLElement.prototype.getBoundingClientRect = real;
    });
    const scrollAway = () => {
      anchorTop = -48;
      fireEvent.scroll(window);
    };

    it('el menú se cierra en vez de quedar pegado al borde de la ventana, y el foco vuelve al botón', async () => {
      const user = userEvent.setup();
      render(<DropdownMenu ariaLabel="Más acciones" items={[{ key: 'delete', label: 'Borrar' }]} trigger={(props) => <button type="button" data-anchor="" {...props}>Más</button>} />);
      await user.click(screen.getByRole('button', { name: 'Más' }));
      expect(screen.getByRole('menu').style.top).toBe('234px');
      scrollAway();
      expect(screen.queryByRole('menu')).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Más' })).toHaveFocus();
    });

    it('un popover también se cierra', async () => {
      const user = userEvent.setup();
      render(
        <Popover ariaLabel="Detalle" trigger={(props) => <button type="button" data-anchor="" {...props}>Ver</button>}>
          <button type="button">Adentro</button>
        </Popover>,
      );
      await user.click(screen.getByRole('button', { name: 'Ver' }));
      scrollAway();
      expect(screen.queryByRole('dialog', { name: 'Detalle' })).not.toBeInTheDocument();
    });

    it('el tooltip se oculta y vuelve cuando el botón vuelve a verse', async () => {
      render(
        <Tooltip content="Editar">
          <button type="button" data-anchor="">
            Lápiz
          </button>
        </Tooltip>,
      );
      act(() => screen.getByRole('button', { name: 'Lápiz' }).focus());
      const tip = screen.getByRole('tooltip');
      expect(tip.style.visibility).toBe('');
      scrollAway();
      expect(tip.style.visibility).toBe('hidden');
      anchorTop = 120;
      fireEvent.scroll(window);
      expect(tip.style.visibility).toBe('');
      expect(tip.style.top).toMatch(/px$/);
    });
  });

  it('sin la API de popover todo sigue como antes: posición por CSS', async () => {
    delete proto.showPopover;
    const user = userEvent.setup();
    render(
      <Tooltip content="Descargar">
        <button type="button">Bajar</button>
      </Tooltip>,
    );
    await user.hover(screen.getByRole('button', { name: 'Bajar' }));
    const tip = screen.getByRole('tooltip');
    expect(tip).not.toHaveAttribute('popover');
    expect(tip.style.top).toBe('');
  });
});
