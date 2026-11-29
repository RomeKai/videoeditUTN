'use client';

import { useBrandKit } from '@/api/hooks';
import { BRAND_KIT_RERENDER_NOTE, BRAND_KIT_RERENDER_NOTE_PARTIAL, kitUnusableNotes } from '@/lib/brand-kit';

/**
 * Next to the kit of a project: one line per file of the kit that no render can draw (`font_unusable`,
 * `logo_unusable`), asking to upload it again. Nothing for a kit that is fine, or without a kit.
 */
export function KitUnusableNote({ kitId }: { kitId: string | null | undefined }) {
  const kit = useBrandKit(kitId);
  return (
    <>
      {kitUnusableNotes(kit.data).map((note) => (
        <small key={note} role="note" style={{ display: 'block', color: 'var(--warn)' }}>
          {note}
        </small>
      ))}
    </>
  );
}

/**
 * What the paid re-render says about the kit: that it draws the project's kit, and, when a file of the kit
 * cannot be drawn, exactly that. It never promises a font or a logo this render cannot apply.
 */
export function BrandKitRenderNote({ kitId }: { kitId: string | null | undefined }) {
  const kit = useBrandKit(kitId);
  const notes = kitUnusableNotes(kit.data);
  return (
    <>
      <p className="t-small muted">{notes.length === 0 ? BRAND_KIT_RERENDER_NOTE : BRAND_KIT_RERENDER_NOTE_PARTIAL}</p>
      {notes.map((note) => (
        <p key={note} role="note" className="t-small" style={{ color: 'var(--warn)' }}>
          {note}
        </p>
      ))}
    </>
  );
}
