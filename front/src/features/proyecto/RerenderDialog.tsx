'use client';

import Link from 'next/link';
import { useEffect, useId, useState } from 'react';
import type { Plan } from '@/api/contracts/billing';
import type { AspectRatio, Clip, EditingStyle, Layout, PipCorner, Project, RerenderRequest, SubtitlePosition, SubtitleSize } from '@/api/contracts/projects';
import { ApiError } from '@/api/errors';
import { usePricing, useRerenderProject, useWallet } from '@/api/hooks';
import { ConfirmCostDialog, useBillingDialogs } from '@/dialogs';
import { BrandKitRenderNote } from '@/features/brand-kits/KitUnusable';
import { LAYOUT_HINTS, PIP_CORNERS, alwaysFollowsFaces, availableLayouts, SUBTITLE_COLORS, TRENDING_COLORS, TRENDING_TEXT_MAX, WORDS_PER_LINE } from '@/features/proyectos/new-project-config';
import { RERENDER_APPLIES_SAVED } from '@/lib/brand-kit';
import { billedSeconds } from '@/features/revision/lib/time';
import { errorMessage, planLimitKind } from '@/lib/error-messages';
import { formatDuration, normalizeHex } from '@/lib/format';
import { estimateCost } from '@/lib/pricing';
import { LABELS } from '@/lib/project-status';
import { usePlan } from '@/shell/session';
import { Banner, Button, Dialog, Field, Input, SegmentedControl, Select, Stepper, Switch, Tokens, useToast } from '@/ui';
import { clipDuration } from './model';
import styles from './ResultScreen.module.css';

const STYLES: EditingStyle[] = ['dynamic', 'minimalist', 'vlog', 'hormozi'];
const SIZES: SubtitleSize[] = ['small', 'medium', 'large'];
const POSITIONS: SubtitlePosition[] = ['top', 'center', 'bottom'];
/** The formats of «Nuevo proyecto», with the same names. */
const RATIOS: Array<{ value: AspectRatio; name: string }> = [
  { value: '9:16', name: 'Vertical' },
  { value: '1:1', name: 'Cuadrado' },
  { value: '16:9', name: 'Horizontal' },
];

/**
 * The layouts the dialog offers: the ones of «Nuevo proyecto» (with «Zoom guiado (IA)» and «Automático (IA)» only
 * when the backend has each on), and always the one the project has, so it shows as it is.
 */
export function rerenderLayouts(current: Layout, guidedZoomEnabled: boolean, autoLayoutEnabled = false): Layout[] {
  const offered = availableLayouts(guidedZoomEnabled, autoLayoutEnabled);
  return offered.includes(current) ? offered : [...offered, current];
}

/** What a render reads and `POST /projects/{id}/rerender/` accepts (RERENDER_FIELDS of views_clips.py). */
export interface RerenderStyle {
  aspect_ratio: AspectRatio;
  editing_style: EditingStyle;
  render_layout: Layout;
  pip_corner: PipCorner;
  trending_color: string;
  trending_text: string;
  use_facetracking: boolean;
  remove_silences: boolean;
  add_subtitles: boolean;
  subtitle_size: SubtitleSize;
  subtitle_position: SubtitlePosition;
  subtitle_color: string;
  subtitle_words_per_segment: number;
}

export function styleOfProject(project: Project): RerenderStyle {
  return {
    aspect_ratio: project.aspect_ratio,
    editing_style: project.editing_style,
    render_layout: project.render_layout,
    pip_corner: project.pip_corner,
    // #RRGGBB as the contract asks: a color saved another way ('#fff', a name) would not pass the request.
    trending_color: normalizeHex(project.trending_color, TRENDING_COLORS[0].value),
    trending_text: project.trending_text.slice(0, TRENDING_TEXT_MAX),
    use_facetracking: project.use_facetracking,
    remove_silences: project.remove_silences,
    add_subtitles: project.add_subtitles,
    subtitle_size: project.subtitle_size,
    subtitle_position: project.subtitle_position,
    subtitle_color: normalizeHex(project.subtitle_color, SUBTITLE_COLORS[0].value),
    subtitle_words_per_segment: Math.max(WORDS_PER_LINE.min, Math.round(project.subtitle_words_per_segment) || WORDS_PER_LINE.min),
  };
}

/**
 * Body of the rerender. The options of a layout only travel with that layout (the corner with PiP, the border
 * and the text with Trending) and the look of the subtitles only when there are subtitles: what is not sent
 * stays as the project has it. «Quien habla» always follows faces, as in «Nuevo proyecto».
 */
export function buildRerenderBody(style: RerenderStyle): RerenderRequest {
  return {
    aspect_ratio: style.aspect_ratio,
    editing_style: style.editing_style,
    render_layout: style.render_layout,
    ...(style.render_layout === 'pip' ? { pip_corner: style.pip_corner } : {}),
    ...(style.render_layout === 'trending' ? { trending_color: style.trending_color, trending_text: style.trending_text.trim() } : {}),
    use_facetracking: alwaysFollowsFaces(style.render_layout) || style.use_facetracking,
    remove_silences: style.remove_silences,
    add_subtitles: style.add_subtitles,
    ...(style.add_subtitles
      ? {
          subtitle_size: style.subtitle_size,
          subtitle_position: style.subtitle_position,
          subtitle_color: style.subtitle_color,
          subtitle_words_per_segment: style.subtitle_words_per_segment,
        }
      : {}),
  };
}

/** Whether the body asks for something the project does not have yet (colors without looking at the case). */
export function changesStyle(project: Project, body: RerenderRequest): boolean {
  const current = project as unknown as Record<string, unknown>;
  const same = (a: unknown, b: unknown) => (typeof a === 'string' && typeof b === 'string' ? a.toLowerCase() === b.toLowerCase() : a === b);
  return Object.entries(body).some(([key, value]) => !same(current[key], value));
}

/**
 * The clips a rerender of the project renders. The backend says it (`project.rerender`, the rule of
 * ProjectRerenderView): its one clip in a whole video; in a clips project, the delivered and the failed ones
 * and the drafts a render paid for and never delivered, never a suggestion of the review. A backend from
 * before the field: what the clips let us know (a paid draft only shows while it is queued).
 */
export function rerenderClipsOf(project: Pick<Project, 'project_type' | 'clips' | 'rerender'>): Clip[] {
  if (project.rerender) {
    const ids = new Set(project.rerender.clip_ids);
    return project.clips.filter((clip) => ids.has(clip.id));
  }
  return project.project_type === 'single_edit' ? project.clips : project.clips.filter((clip) => clip.status !== 'draft' || clip.render_queued === true);
}

/** Seconds a rerender prices: the backend's number when it sends it. */
export function rerenderSeconds(project: Pick<Project, 'project_type' | 'clips' | 'rerender'>): number {
  return project.rerender?.seconds ?? rerenderClipsOf(project).reduce((total, clip) => total + clipDuration(clip), 0);
}

const PENDING_POSTS = ['SCHEDULED', 'QUEUED', 'PROCESSING'];

/**
 * Why the project cannot be rendered again now, known before asking: a clip with a file has a publication
 * scheduled or going out (409 `posts_pending`: that post goes out with the file it was confirmed with).
 */
export function rerenderPostsBlock(project: Pick<Project, 'project_type' | 'clips' | 'rerender'>): string | undefined {
  const waiting = rerenderClipsOf(project).filter(
    (clip) => (clip.s3_object_key || clip.status === 'completed' || clip.status === 'published') && (clip.posts ?? []).some((post) => PENDING_POSTS.includes(post.status)),
  );
  const first = waiting[0];
  if (!first) return undefined;
  const more = waiting.length - 1;
  return `Hay publicaciones programadas de «${first.title}»${more > 0 ? ` (y ${more} más)` : ''}: cancelalas o esperá a que salgan antes de cambiar el formato.`;
}

/** The plan renders up to `max_video_duration_seconds` at once, and a rerender is the sum of its clips (403 `duration`). */
export function rerenderPlanBlock(seconds: number, plan: Pick<Plan, 'name' | 'max_video_duration_seconds'> | null | undefined): string | undefined {
  if (!plan || billedSeconds(seconds) <= plan.max_video_duration_seconds) return undefined;
  return `Tu plan ${plan.name} renderiza hasta ${formatDuration(plan.max_video_duration_seconds)} por vez y esto suma ${formatDuration(billedSeconds(seconds))}. Acortá o borrá clips, o cambiá de plan.`;
}

export interface RerenderDialogProps {
  open: boolean;
  onClose: () => void;
  project: Project;
  /** Seconds that get rendered again (the sum of the clips). `rerenderSeconds(project)` when absent. */
  durationSeconds?: number;
}

/** Cost of rendering `durationSeconds` again at the project's resolution, with the plan's discount. Null until prices load. */
export function useRerenderEstimate(project: Pick<Project, 'metadata'>, durationSeconds: number) {
  const pricing = usePricing();
  const { plan, isLoading } = usePlan();
  const resolution = project.metadata.render_resolution ?? '720p';
  // Not before the plan is known: its discount is part of the price, and the number would change on screen.
  const estimate = pricing.data && !isLoading ? estimateCost({ durationSeconds: billedSeconds(durationSeconds), resolution }, pricing.data, plan) : null;
  return { estimate, resolution, plan, pricing: pricing.data ?? null };
}

function Swatches({ label, colors, value, onChange }: { label: string; colors: ReadonlyArray<{ value: string; label: string }>; value: string; onChange: (value: string) => void }) {
  const id = useId();
  // A color that is not one of the palette (a brand kit's, an older project's) stays selectable as «Actual».
  const all = colors.some((color) => color.value.toLowerCase() === value.toLowerCase()) ? colors : [...colors, { value, label: `Actual (${value})` }];
  return (
    <div className={styles.swatchField}>
      <span className={styles.swatchLabel} id={id}>
        {label}
      </span>
      <div className={styles.swatches} role="group" aria-labelledby={id}>
        {all.map((color) => (
          <button
            key={color.value}
            type="button"
            className={styles.swatchBtn}
            aria-pressed={color.value.toLowerCase() === value.toLowerCase()}
            aria-label={color.label}
            title={color.label}
            onClick={() => onChange(color.value)}
          >
            <span style={{ background: color.value }} />
          </button>
        ))}
      </div>
    </div>
  );
}

/**
 * «Volver a renderizar con otro estilo» / «Renderizar todo de nuevo»: first what the render reads (format,
 * style, layout, faces, subtitles), then the cost (dialog D1). A 402 opens the insufficient balance dialog.
 * The style is the project's: every clip is rendered again with it.
 */
export function RerenderDialog({ open, onClose, project, durationSeconds }: RerenderDialogProps) {
  const toast = useToast();
  const billing = useBillingDialogs();
  const wallet = useWallet({ enabled: open });
  const rerender = useRerenderProject(project.id);
  const seconds = durationSeconds ?? rerenderSeconds(project);
  const { estimate, resolution, plan, pricing } = useRerenderEstimate(project, seconds);
  const [step, setStep] = useState<'style' | 'cost'>('style');
  const [style, setStyle] = useState<RerenderStyle>(() => styleOfProject(project));
  const set = (patch: Partial<RerenderStyle>) => setStyle((current) => ({ ...current, ...patch }));
  const wordsId = useId();

  // Reset when it opens, not while it is open: a poll of the project must not undo what the user is choosing.
  useEffect(() => {
    if (!open) return;
    setStep('style');
    setStyle(styleOfProject(project));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, project.id]);

  const close = () => {
    rerender.reset();
    onClose();
  };
  const body = buildRerenderBody(style);
  const changed = changesStyle(project, body);
  const single = project.project_type === 'single_edit';
  const title = single ? 'Volver a renderizar con otro estilo' : 'Renderizar todo de nuevo';
  const facesForced = alwaysFollowsFaces(style.render_layout);
  const postsBlock = rerenderPostsBlock(project);
  const planBlock = rerenderPlanBlock(seconds, plan);
  const blocked = postsBlock ?? planBlock;
  const styleOptions = (STYLES.includes(style.editing_style) || style.editing_style !== project.editing_style ? STYLES : [...STYLES, project.editing_style]).map((value) => ({
    value,
    label: LABELS.editing_style[value],
  }));

  if (step === 'cost' && estimate) {
    return (
      <ConfirmCostDialog
        open={open}
        onClose={close}
        title={single ? 'Volver a renderizar' : 'Renderizar todo de nuevo'}
        subtitle={`${project.title} · ${style.aspect_ratio} · estilo ${LABELS.editing_style[style.editing_style]} · ${LABELS.render_layout[style.render_layout]}`}
        durationSeconds={billedSeconds(seconds)}
        resolution={resolution}
        estimate={estimate}
        planName={plan?.name}
        balance={wallet.data?.available_balance ?? 0}
        baseRate={pricing?.base_cost_per_second_720p}
        confirmLabel="Renderizar"
        loading={rerender.isPending}
        error={rerender.isError ? errorMessage(rerender.error, 'No pudimos empezar el render.') : undefined}
        onConfirm={() =>
          rerender.mutate(body, {
            onSuccess: () => {
              toast.success('Render en marcha. Te avisamos cuando termine.');
              onClose();
            },
            onError: (error) => {
              // Over the plan: the backend's own sentence (it is about these clips), not the one of a new video.
              if (error instanceof ApiError && error.isPlanLimit) {
                billing.showPlanLimit({
                  kind: planLimitKind(error),
                  detail: error.message,
                  ...(planLimitKind(error) === 'duration' ? { title: 'Estos clips superan lo que tu plan renderiza por vez' } : {}),
                  dismissLabel: 'Cerrar',
                });
                close();
              } else if (billing.handleError(error, { concept: 'Costo del render' })) close();
            },
          })
        }
      />
    );
  }

  return (
    <Dialog
      open={open}
      onClose={close}
      size="lg"
      title={title}
      description={
        single
          ? 'Se genera el video de nuevo con lo que elijas acá, con el recorte que tiene guardado. La resolución no cambia.'
          : 'Se renderizan de nuevo todos los clips del proyecto con lo que elijas acá: el formato y el estilo son del proyecto, no de un clip. Cada clip sale con su recorte guardado (si lo cambiaste y no lo renderizaste, sale el nuevo). La resolución no cambia.'
      }
      footer={
        <>
          <Button variant="ghost" onClick={close}>
            Cancelar
          </Button>
          <Button
            variant="primary"
            disabled={!estimate || !wallet.data || Boolean(blocked)}
            data-autofocus
            onClick={() => {
              if (!estimate || !wallet.data || blocked) return;
              // The estimate already says it does not fit: straight to "No te alcanza el saldo" (D2).
              if (estimate.total > wallet.data.available_balance) {
                billing.showInsufficientBalance({ required: estimate.total, concept: 'Costo del render' });
                close();
                return;
              }
              setStep('cost');
            }}
          >
            Ver el costo
          </Button>
        </>
      }
    >
      <div className={styles.formScroll}>
        <div className={styles.form}>
        <div className={styles.swatchField}>
          <span className={styles.swatchLabel}>Formato</span>
          <SegmentedControl<AspectRatio>
            ariaLabel="Formato de salida"
            value={style.aspect_ratio}
            onChange={(value) => set({ aspect_ratio: value })}
            options={RATIOS.map((ratio) => ({
              value: ratio.value,
              ariaLabel: `${ratio.value} ${ratio.name}`,
              label: (
                <>
                  <span className="num">{ratio.value}</span> {ratio.name}
                </>
              ),
            }))}
          />
        </div>
        <div className={styles.formGrid}>
          <Field label="Estilo de edición">
            <Select value={style.editing_style} onChange={(event) => set({ editing_style: event.target.value as EditingStyle })} options={styleOptions} />
          </Field>
          <Field label="Layout">
            <Select
              value={style.render_layout}
              onChange={(event) => set({ render_layout: event.target.value as Layout })}
              options={rerenderLayouts(project.render_layout, pricing?.guided_zoom_enabled === true, pricing?.auto_layout_enabled === true).map((value) => ({ value, label: LABELS.render_layout[value] }))}
            />
          </Field>
        </div>
        <p className="t-small muted" aria-live="polite">
          {LAYOUT_HINTS[style.render_layout]}
        </p>
        {style.render_layout === 'pip' ? (
          <Field label="Esquina de la cámara">
            <Select value={style.pip_corner} onChange={(event) => set({ pip_corner: event.target.value as PipCorner })} options={PIP_CORNERS.map((value) => ({ value, label: LABELS.pip_corner[value] }))} />
          </Field>
        ) : null}
        {style.render_layout === 'trending' ? (
          <>
            <Swatches label="Color del borde" colors={TRENDING_COLORS} value={style.trending_color} onChange={(value) => set({ trending_color: value })} />
            <Field label="Texto arriba del video" hint={`Opcional, hasta ${TRENDING_TEXT_MAX} caracteres. Los emojis no se dibujan.`}>
              <Input value={style.trending_text} maxLength={TRENDING_TEXT_MAX} placeholder="Lo que nadie te cuenta" autoComplete="off" onChange={(event) => set({ trending_text: event.target.value })} />
            </Field>
          </>
        ) : null}
        <Switch
          checked={facesForced || style.use_facetracking}
          disabled={facesForced}
          onChange={(value) => set({ use_facetracking: value })}
          label="Seguir caras"
          description={style.render_layout === 'auto' ? 'Prendido: el layout Automático (IA) sigue las caras en las escenas donde hay una persona.' : facesForced ? 'Prendido: el layout Quien habla siempre sigue caras para saber quién habla.' : 'El encuadre sigue a quien aparece en cámara.'}
        />
        <Switch checked={style.remove_silences} onChange={(value) => set({ remove_silences: value })} label="Quitar silencios" description="Recorta las pausas largas dentro de cada clip." />
        <Switch checked={style.add_subtitles} onChange={(value) => set({ add_subtitles: value })} label="Subtítulos" description="Se escriben con lo que se dice en el video." />
        {style.add_subtitles ? (
          <>
            <div className={styles.formGrid}>
              <Field label="Tamaño de los subtítulos">
                <Select value={style.subtitle_size} onChange={(event) => set({ subtitle_size: event.target.value as SubtitleSize })} options={SIZES.map((value) => ({ value, label: LABELS.subtitle_size[value] }))} />
              </Field>
              <Field label="Posición de los subtítulos">
                <Select
                  value={style.subtitle_position}
                  onChange={(event) => set({ subtitle_position: event.target.value as SubtitlePosition })}
                  options={POSITIONS.map((value) => ({ value, label: LABELS.subtitle_position[value] }))}
                />
              </Field>
            </div>
            <div className={styles.formGrid}>
              <Swatches label="Color de los subtítulos" colors={SUBTITLE_COLORS} value={style.subtitle_color} onChange={(value) => set({ subtitle_color: value })} />
              <div className={styles.swatchField}>
                <span className={styles.swatchLabel} id={wordsId}>
                  Palabras por línea
                </span>
                <div role="group" aria-labelledby={wordsId}>
                  <Stepper
                    value={style.subtitle_words_per_segment}
                    min={WORDS_PER_LINE.min}
                    max={WORDS_PER_LINE.max}
                    onChange={(value) => set({ subtitle_words_per_segment: value })}
                    decrementLabel="Una palabra menos"
                    incrementLabel="Una palabra más"
                  />
                </div>
              </div>
            </div>
          </>
        ) : null}
        {/* Nothing changed here is still another video when the clips lack the saved style (a kit saved or edited since). */}
        {!changed ? <p className="t-small muted">{project.render_outdated ? RERENDER_APPLIES_SAVED : 'Todavía no cambiaste nada: saldría el mismo video.'}</p> : null}
        {/* The kit is not chosen here: this render draws the one the project has (its PATCH saves it for free). */}
        <BrandKitRenderNote kitId={project.brand_kit} />
        </div>
      </div>
      {postsBlock ? <Banner tone="warn">{postsBlock}</Banner> : null}
      {!postsBlock && planBlock ? (
        <Banner
          tone="warn"
          action={
            <Link className="lnk" href="/uso/planes">
              Ver planes
            </Link>
          }
        >
          {planBlock}
        </Banner>
      ) : null}
        <p className={styles.formCost} aria-live="polite">
          <span>Costo estimado</span>
          {estimate ? <Tokens value={estimate.total} /> : <span className="muted">Calculando…</span>}
          <small className="muted">
            Depende de la duración y de la resolución (<span className="num">{resolution}</span>), no del formato ni del estilo.
          </small>
        </p>
    </Dialog>
  );
}
