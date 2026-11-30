'use client';

import { useLayoutEffect, useRef, type RefObject } from 'react';
import { MODAL_OPENED_EVENT } from './overlay';

export interface AnchoredOptions {
  side: 'top' | 'bottom';
  align: 'center' | 'start' | 'end';
}

/** Space between the anchor and the floating element (the same 6 px of the CSS fallback). */
const GAP = 6;
/** Minimum distance to the edges of the window. */
const MARGIN = 8;

const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(value, Math.max(min, max)));

/**
 * Where a floating element of `width` × `height` goes, in viewport coordinates: on `side` of the anchor
 * (flipped when it does not fit there and it does on the other side), aligned as asked and kept inside the window.
 */
export function placeAnchored(
  anchor: Pick<DOMRect, 'top' | 'bottom' | 'left' | 'right' | 'width'>,
  size: { width: number; height: number },
  viewport: { width: number; height: number },
  { side, align }: AnchoredOptions,
): { top: number; left: number } {
  const above = anchor.top - GAP - size.height;
  const below = anchor.bottom + GAP;
  const fitsAbove = above >= MARGIN;
  const fitsBelow = below + size.height <= viewport.height - MARGIN;
  let top = side === 'top' ? above : below;
  if (side === 'top' && !fitsAbove && fitsBelow) top = below;
  else if (side === 'bottom' && !fitsBelow && fitsAbove) top = above;
  const left =
    align === 'start' ? anchor.left : align === 'end' ? anchor.right - size.width : anchor.left + anchor.width / 2 - size.width / 2;
  return {
    top: Math.round(clamp(top, MARGIN, viewport.height - size.height - MARGIN)),
    left: Math.round(clamp(left, MARGIN, viewport.width - size.width - MARGIN)),
  };
}

/**
 * Whether any part of the anchor can be seen: inside the window and inside every ancestor that clips or
 * scrolls its content (a row scrolled out of the page, a column scrolled out of a wide table).
 */
export function anchorInView(anchor: HTMLElement): boolean {
  const rect = anchor.getBoundingClientRect();
  // Not laid out (or a DOM without layout): nothing to decide with.
  if (rect.width === 0 && rect.height === 0) return true;
  let top = Math.max(rect.top, 0);
  let left = Math.max(rect.left, 0);
  let bottom = Math.min(rect.bottom, window.innerHeight);
  let right = Math.min(rect.right, document.documentElement.clientWidth || window.innerWidth);
  for (let parent = anchor.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
    const style = getComputedStyle(parent);
    if (style.overflowX === 'visible' && style.overflowY === 'visible') continue;
    const box = parent.getBoundingClientRect();
    top = Math.max(top, box.top);
    left = Math.max(left, box.left);
    bottom = Math.min(bottom, box.bottom);
    right = Math.min(right, box.right);
  }
  return bottom > top && right > left;
}

/**
 * Shows a tooltip or a menu in the browser's top layer (Popover API, `popover="manual"`), placed next to its
 * anchor with fixed coordinates. The element stays where it is in the DOM (focus trap, outside-click and
 * Escape keep working as before) but nothing can clip it or cover it: not an ancestor with `overflow: hidden`
 * (the thumbnail of a clip card), not a stacking context, not the edge of a scroll area.
 *
 * When its anchor scrolls out of view it must not stay pinned to the edge of the window, over whatever is
 * there: with `onAnchorHidden` the owner closes it (menus and panels); without it the element is hidden
 * until the anchor is back (tooltips). It is also placed again when the anchor or the element change size.
 *
 * It leaves the top layer when a modal dialog opens after it, so the dialog covers it as it always did.
 *
 * Where the Popover API is missing, nothing happens and the element keeps its CSS position (absolute, next to
 * the anchor): the look before this hook.
 */
export function useAnchoredTopLayer(
  open: boolean,
  anchorRef: RefObject<HTMLElement | null>,
  floatingRef: RefObject<HTMLElement | null>,
  { side, align }: AnchoredOptions,
  onAnchorHidden?: () => void,
): void {
  const onAnchorHiddenRef = useRef(onAnchorHidden);
  onAnchorHiddenRef.current = onAnchorHidden;
  useLayoutEffect(() => {
    if (!open) return;
    const anchor = anchorRef.current;
    const node = floatingRef.current;
    if (!anchor || !node || typeof node.showPopover !== 'function') return;
    node.setAttribute('popover', 'manual');
    try {
      node.showPopover();
    } catch {
      node.removeAttribute('popover');
      return;
    }
    const place = () => {
      if (!anchorInView(anchor)) {
        // Hidden at once (not clickable), then closed if it has an owner that can.
        node.style.visibility = 'hidden';
        onAnchorHiddenRef.current?.();
        return;
      }
      node.style.visibility = '';
      const { top, left } = placeAnchored(
        anchor.getBoundingClientRect(),
        { width: node.offsetWidth, height: node.offsetHeight },
        { width: document.documentElement.clientWidth, height: window.innerHeight },
        { side, align },
      );
      node.style.top = `${top}px`;
      node.style.left = `${left}px`;
    };
    place();
    // A list that refreshes can change the size of the row while this is open.
    const sizes = typeof ResizeObserver === 'function' ? new ResizeObserver(place) : null;
    sizes?.observe(anchor);
    sizes?.observe(node);
    const leave = () => {
      window.removeEventListener('scroll', place, true);
      window.removeEventListener('resize', place);
      sizes?.disconnect();
      node.style.visibility = '';
      document.removeEventListener(MODAL_OPENED_EVENT, leave);
      if (!node.isConnected || !node.hasAttribute('popover')) return;
      try {
        node.hidePopover();
      } catch {
        // Already hidden.
      }
      node.removeAttribute('popover');
      node.style.top = '';
      node.style.left = '';
    };
    // Capture: any scroll area between the anchor and the window moves the anchor.
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    // A dialog that opens later (session expired, a confirmation) must cover this: back to the CSS position,
    // under the dialog's backdrop. What opens inside that dialog comes after this event and is not affected.
    document.addEventListener(MODAL_OPENED_EVENT, leave);
    // Closing unmounts the element; if it is still there (the options changed), it goes back to the CSS position.
    return leave;
  }, [open, side, align, anchorRef, floatingRef]);
}
