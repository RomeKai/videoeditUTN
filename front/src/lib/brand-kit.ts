/**
 * The brand kit is stored with the project, but no render, layout or subtitle reads it yet
 * (documents/ia/06): every screen that chooses or shows a kit says so with the same words,
 * and changing it is free (PATCH projects/:id/, never a paid render).
 */
export const BRAND_KIT_NOT_APPLIED = 'Por ahora el brand kit se guarda con el proyecto, pero todavía no se aplica a los clips.';

/** The same, folded into a row or a line. */
export const BRAND_KIT_NOT_APPLIED_SHORT = 'Todavía no se aplica a los clips.';

/** What changing the kit of a project costs: nothing. */
export const BRAND_KIT_FREE = 'Cambiarlo es gratis: no se vuelve a renderizar nada.';

/** In the paid re-render: the kit is not part of it. */
export const BRAND_KIT_RERENDER_NOTE = 'El brand kit no cambia el video: todavía no se aplica a los clips. Cambiarlo es gratis, desde los detalles del proyecto.';
