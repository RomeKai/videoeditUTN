/**
 * The render applies the project's brand kit (documents/ia/06): its font and its colors on the subtitles, and its
 * logo over the video. The intro and the outro are stored and not applied yet. Every screen that chooses or shows
 * a kit says so with the same words. Saving a kit in a project is free (PATCH projects/:id/); the clips already
 * rendered get it when they are rendered again, which is a paid render like any change of style.
 */
export const BRAND_KIT_APPLIES = 'El brand kit aplica la fuente, los colores de los subtítulos y el logo a los clips. La intro y el outro todavía no.';

/** The same, folded into a row or a line. */
export const BRAND_KIT_APPLIES_SHORT = 'Aplica la fuente, los colores de los subtítulos y el logo.';

/** What changing the kit of a project costs: nothing to save it; the clips it already has need a render to get it. */
export const BRAND_KIT_FREE = 'Guardarlo es gratis. Cambiar el brand kit cambia el video: los clips que ya tenés lo toman cuando los volvés a renderizar, con el costo de ese render.';

/** Where a kit is edited: the projects that use it. */
export const BRAND_KIT_EDIT_NOTE = 'Si cambiás la fuente, los colores o el logo de un kit que ya usan tus proyectos, sus clips lo toman cuando los volvés a renderizar.';

/** In the paid re-render: it draws the project's kit. */
export const BRAND_KIT_RERENDER_NOTE = 'Este render aplica el brand kit del proyecto: la fuente, los colores de los subtítulos y el logo. Si cambiaste el kit, los clips lo toman acá.';

/** Next to the kit of a project whose delivered clips do not have the saved style yet (`render_outdated`). */
export const BRAND_KIT_PENDING = 'Los clips todavía no tienen el estilo guardado del proyecto (el brand kit incluido). Volvé a renderizarlos para aplicarlo.';

/** Which text color wins (VideoProject.DEFAULT_SUBTITLE_COLOR in the backend): the kit's, unless the person chose one. */
export const BRAND_KIT_COLOR_RULE = 'Con un kit, los subtítulos usan su color de texto mientras dejes el amarillo por defecto; si elegís otro color, gana el tuyo.';

/** Why «Cambiar» the kit of a project is off while it renders: the render reads the kit (409 from the API). */
export const BRAND_KIT_WAITS_RENDER = 'El proyecto se está renderizando: esperá a que termine para cambiar el brand kit.';

/** In the paid re-render, with nothing changed, over clips that do not have the saved style yet (`render_outdated`). */
export const RERENDER_APPLIES_SAVED = 'Los clips todavía no tienen el estilo guardado del proyecto: este render lo aplica.';
