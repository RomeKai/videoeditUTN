'use client';

import Link from 'next/link';
import { useEffect, useState, type FormEvent } from 'react';
import { ApiError } from '@/api/errors';
import type { ScheduledPost, SocialAccount } from '@/api/contracts/social';
import { seoPending, useProject, useRegeneratePostSeo, useUpdatePost } from '@/api/hooks';
import { ConfirmDialog, useBillingDialogs } from '@/dialogs';
import { errorMessage } from '@/lib/error-messages';
import { formatDateTime, formatNumber, formatTimeZone } from '@/lib/format';
import { usePlan } from '@/shell/session';
import { Badge, Banner, Button, Field, Input, NETWORKS, NetworkChip, Num, Skeleton, Spinner, Textarea, cx, useToast } from '@/ui';
import { PostThumb, StatusBadge } from './PostBits';
import type { PostActions } from './PostList';
import { forgetDraft } from './draftRegistry';
import { hasAiText } from './publish';
import styles from './Publicaciones.module.css';
import {
  NETWORK_NOUN,
  accountLabel,
  accountOf,
  dayKey,
  failureMessage,
  formatHashtags,
  fromInputs,
  isCancellable,
  isEditable,
  isStuck,
  mayBeOut,
  needsReconnect,
  parseHashtags,
  shortDayTime,
  textLength,
  textOrigin,
  tiktokSummary,
  timeKey,
  timeZoneLabel,
} from './posts';

/** How long the backend keeps looking for the link of a published post. */
const LINK_WAIT_MS = 48 * 3_600_000;

const ACCOUNT_STATUS = {
  connected: { label: 'Conectada', tone: 'ok' },
  expired: { label: 'Vencida', tone: 'warn' },
  disconnected: { label: 'Sin conectar', tone: 'neutral' },
} as const;

function EditForm({ post, account, onDone }: { post: ScheduledPost; account?: SocialAccount; onDone: () => void }) {
  const toast = useToast();
  const billing = useBillingDialogs();
  const update = useUpdatePost();
  const scheduled = post.status === 'SCHEDULED';
  const regenerate = useRegeneratePostSeo();
  const planInfo = usePlan();
  const project = useProject(post.clip.project_id);
  // The text of the post as the form last took it: the post can change under it (its AI text lands while it is open).
  const [opened, setOpened] = useState(() => ({ caption: post.caption, hashtags: post.hashtags, overAi: hasAiText(post) }));
  const [caption, setCaption] = useState(post.caption);
  const [tags, setTags] = useState(formatHashtags(post.hashtags));
  // `updated_at` of the answer to «Regenerar»: until the post on screen catches up with it, the text is on its way.
  const [asked, setAsked] = useState<string | null>(null);
  const generating = seoPending(post) || regenerate.isPending || (asked !== null && Date.parse(post.updated_at) < Date.parse(asked));
  // «Regenerar» as in the panel (E1): the project asked for the AI text and the plan still includes it.
  // Until the project loads, a post that has (or waits for) an AI text says the same.
  const seoProject = project.data ? project.data.metadata.use_seo === true : post.seo_status !== 'none' || hasAiText(post);
  const canRegenerate = seoProject && (planInfo.isLoading || planInfo.allows('seo'));

  // A text that lands with the form open (the first one, or a «Regenerar») goes into the parts the person
  // did not touch; a part they changed stays theirs and is what «Guardar» sends.
  const serverTags = post.hashtags.join(' ');
  useEffect(() => {
    if (post.caption === opened.caption && serverTags === opened.hashtags.join(' ')) return;
    if (caption === opened.caption) setCaption(post.caption);
    if (parseHashtags(tags).join(' ') === opened.hashtags.join(' ')) setTags(formatHashtags(post.hashtags));
    setOpened({ caption: post.caption, hashtags: post.hashtags, overAi: hasAiText(post) });
    // Only when the text of the post changes: what is typed in between is compared at that moment.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [post.caption, serverTags]);

  // What is typed and not saved: «Regenerar» would replace it, so it asks first.
  const dirty = caption !== opened.caption || parseHashtags(tags).join(' ') !== opened.hashtags.join(' ');
  const [askRegenerate, setAskRegenerate] = useState(false);
  const onRegenerate = () => {
    setAskRegenerate(false);
    regenerate.mutate(post.id, {
      // Only once the request is taken: if it is refused (429, the plan, the network) what was typed stays.
      // Then the new text replaces what is in the boxes, including what was typed (as in the panel): they go
      // back to the text of the post, and the one that arrives takes its place.
      onSuccess: (saved) => {
        setCaption(saved.caption);
        setTags(formatHashtags(saved.hashtags));
        setOpened({ caption: saved.caption, hashtags: saved.hashtags, overAi: hasAiText(saved) });
        setErrors({});
        setAsked(saved.updated_at);
      },
      onError: (error) => {
        if (billing.handleError(error)) return;
        if (error instanceof ApiError && error.isConflict) {
          toast.error('La publicación ya está saliendo: su texto no cambia.');
          return onDone();
        }
        toast.error(errorMessage(error, 'No pudimos generar el texto de nuevo.'));
      },
    });
  };
  const [day, setDay] = useState(dayKey(new Date(post.publish_at)));
  const [time, setTime] = useState(timeKey(new Date(post.publish_at)));
  const [errors, setErrors] = useState<{ caption?: string; hashtags?: string; when?: string }>({});

  const hashtags = parseHashtags(tags);
  const limit = account?.limits.caption_max_chars ?? 2200;
  const maxTags = account?.limits.hashtags_max ?? 30;
  const length = textLength(caption, hashtags);
  const over = length - limit;
  const network = NETWORK_NOUN[post.platform];

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const found: typeof errors = {};
    if (over > 0) found.caption = `Sobran ${formatNumber(over)} caracteres. ${network} no acepta textos de más de ${formatNumber(limit)}, contando los hashtags.`;
    if (hashtags.length > maxTags) found.hashtags = `${network} acepta hasta ${maxTags} hashtags.`;
    const at = scheduled ? fromInputs(day, time) : null;
    if (scheduled && !at) found.when = 'Elegí una fecha y una hora.';
    else if (at && at.getTime() <= Date.now()) found.when = 'Elegí una fecha y una hora que todavía no pasaron.';
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    const moved = at && at.getTime() !== new Date(post.publish_at).getTime();
    // Only what the person changed: a text that landed while the form was open is never replaced by the
    // empty one it opened with (review of #214: moving only the time sent the post out without text).
    const captionChanged = caption !== opened.caption;
    const tagsChanged = hashtags.join(' ') !== opened.hashtags.join(' ');
    const text = {
      ...(captionChanged ? { caption } : {}),
      ...(tagsChanged ? { hashtags } : {}),
      // Written over the AI text the form showed: an empty part removes it instead of falling back to it.
      ...((captionChanged || tagsChanged) && opened.overAi ? { replaces_ai_text: true } : {}),
    };
    update.mutate(
      { id: post.id, ...text, ...(moved && at ? { publish_at: at.toISOString() } : {}) },
      {
        onSuccess: (saved) => {
          // Edited by hand: if it was a helper draft a panel left behind, it is the person's now and nobody discards it.
          forgetDraft(post.id);
          toast.success(moved ? `Reprogramada para el ${shortDayTime(saved.publish_at)}` : 'Cambios guardados');
          onDone();
        },
        onError: (error) => {
          if (billing.handleError(error)) return;
          if (error instanceof ApiError && error.status === 400) {
            const fields = error.fieldErrors;
            const mapped = { caption: fields.caption?.[0], hashtags: fields.hashtags?.[0], when: fields.publish_at?.[0] };
            if (mapped.caption || mapped.hashtags || mapped.when) return setErrors(mapped);
          }
          if (error instanceof ApiError && error.isConflict) {
            toast.error('La publicación ya está saliendo: no se puede editar.');
            return onDone();
          }
          toast.error(errorMessage(error, 'No pudimos guardar los cambios.'));
        },
      },
    );
  };

  return (
    <form className={styles.editForm} onSubmit={onSubmit} noValidate aria-label="Editar la publicación">
      {scheduled ? (
        <div>
          <div className={styles.when}>
            <Field label="Fecha" error={errors.when}>
              <Input type="date" className="num" value={day} min={dayKey(new Date())} onChange={(event) => setDay(event.target.value)} data-autofocus />
            </Field>
            <Field label="Hora">
              <Input type="time" className="num" value={time} onChange={(event) => setTime(event.target.value)} />
            </Field>
          </div>
          <p className="t-label subtle" style={{ marginTop: 6 }}>
            Zona horaria: {timeZoneLabel(fromInputs(day, time) ?? new Date(post.publish_at))}, la de tu navegador.
          </p>
        </div>
      ) : null}
      <Field
        label="Caption"
        error={errors.caption}
        labelAside={
          generating ? (
            <span className={styles.genLabel} role="status">
              <Spinner size={12} />
              Generando texto…
            </span>
          ) : canRegenerate ? (
            <Button variant="ghost" size="sm" iconLeft="retry" onClick={() => (dirty ? setAskRegenerate(true) : onRegenerate())} disabled={update.isPending}>
              Regenerar
            </Button>
          ) : undefined
        }
        hint={generating ? 'El texto nuevo reemplaza lo que no hayas cambiado. Lo que escribas ahora queda como lo dejes.' : undefined}
      >
        <Textarea value={caption} style={{ minHeight: 120 }} onChange={(event) => setCaption(event.target.value)} />
      </Field>
      <Field label="Hashtags" error={errors.hashtags} hint="Separalos con espacios. Cuentan para el límite de caracteres.">
        <Input value={tags} onChange={(event) => setTags(event.target.value)} placeholder="#mendoza #vlog" />
      </Field>
      <div className={styles.countRow}>
        <span>
          <Num>{hashtags.length}</Num> de <Num>{maxTags}</Num> hashtags
        </span>
        <span className={cx('num', over > 0 && styles.countErr)} aria-label={`${formatNumber(length)} de ${formatNumber(limit)} caracteres`}>
          {formatNumber(length)} / {formatNumber(limit)}
        </span>
      </div>
      <div className={styles.detailActions}>
        <Button variant="primary" type="submit" loading={update.isPending}>
          Guardar
        </Button>
        <Button variant="ghost" onClick={onDone} disabled={update.isPending}>
          Cancelar
        </Button>
      </div>
      <ConfirmDialog
        open={askRegenerate}
        onClose={() => setAskRegenerate(false)}
        onConfirm={onRegenerate}
        icon="warning"
        title="¿Regenerar el texto?"
        description="El texto nuevo reemplaza el caption y los hashtags que escribiste y todavía no guardaste."
        confirmLabel="Regenerar"
        cancelLabel="Volver"
      />
    </form>
  );
}

export interface PostDetailProps {
  post: ScheduledPost | undefined;
  /** The same clip in other networks. */
  siblings?: ScheduledPost[];
  accounts?: SocialAccount[];
  actions: PostActions;
  mode: 'view' | 'edit';
  onModeChange: (mode: 'view' | 'edit') => void;
  /** The post is gone (cancelled somewhere else) or could not be loaded. */
  error?: unknown;
  /** Inside the side panel: no paddings or borders of its own. */
  inDrawer?: boolean;
}

/** E2 · detail of one publication: clip, network, text, date, state, and what can be done with it. */
export function PostDetail({ post, siblings = [], accounts, actions, mode, onModeChange, error, inDrawer = false }: PostDetailProps) {
  if (!post) {
    return (
      <div className={cx(inDrawer && styles.inDrawer)}>
        <div className={styles.detailBody}>
          {error ? (
            <Banner tone={error instanceof ApiError && error.isNotFound ? 'neutral' : 'err'} title={error instanceof ApiError && error.isNotFound ? 'Esta publicación ya no existe' : errorMessage(error, 'No pudimos cargar la publicación')}>
              {error instanceof ApiError && error.isNotFound ? 'Puede que alguien la haya cancelado.' : null}
            </Banner>
          ) : (
            <div aria-busy="true" aria-label="Cargando la publicación">
              <Skeleton height={150} />
              <Skeleton height={120} style={{ marginTop: 20 }} />
            </div>
          )}
        </div>
      </div>
    );
  }

  const account = accountOf(accounts, post.platform);
  const network = NETWORKS[post.platform];
  const noun = NETWORK_NOUN[post.platform];
  const failed = post.status === 'FAILED';
  const reconnect = needsReconnect(post, accounts);
  const stuck = isStuck(post);
  const editable = isEditable(post.status);
  const origin = textOrigin(post);
  const busy = actions.busyId === post.id;
  const accountStatus = account ? ACCOUNT_STATUS[account.status] : null;
  // What the person chose in the panel for TikTok (the post carries it: ScheduledPostSerializer.tiktok).
  const tiktok = post.platform === 'TIKTOK' && post.tiktok ? tiktokSummary(post.tiktok) : null;
  // The link of a published post is looked for during 48 h (the backend's sweep): after that, none is promised.
  const noLinkNote =
    post.platform === 'TIKTOK' && post.tiktok?.privacy_level === 'SELF_ONLY'
      ? 'TikTok no da el link de un video privado: buscalo en tu perfil, en los videos privados.'
      : Date.now() - Date.parse(post.publish_at) < LINK_WAIT_MS
        ? 'El link aparece cuando la red lo confirma.'
        : null;

  return (
    <div className={cx(inDrawer && styles.inDrawer)}>
      <div className={styles.detailBody}>
        <div className={styles.dclip}>
          <PostThumb clip={post.clip} duration={post.clip.duration_seconds} className={styles.dthumb} />
          <div className={styles.dmeta}>
            <StatusBadge status={post.status} unconfirmed={mayBeOut(post)} />
            <h3 className="t-h3">{post.clip.title}</h3>
            <Link className={`t-small muted ${styles.ulink}`} href={`/proyectos/${post.clip.project_id}/clips`}>
              {post.clip.project_title}
            </Link>
          </div>
        </div>

        {failed ? (
          <Banner tone="err" live="alert" title={failureMessage(post, accounts)}>
            {/* An uncertain outcome is not "no se publicó": the title already says it may be out. */}
            Falló el <Num>{formatDateTime(post.updated_at)}</Num>. {mayBeOut(post) ? 'Puede que el clip se haya publicado igual.' : 'El clip no se publicó.'}
          </Banner>
        ) : null}
        {stuck ? (
          <Banner tone="warn" title="Está tardando más de lo normal">
            Si sigue así, podés reintentar la publicación. Antes, fijate en {noun} si ya salió: reintentar la publica de nuevo.
          </Banner>
        ) : null}
        {post.status === 'DRAFT' ? (
          <Banner tone="neutral" title="Es un borrador">
            Todavía no tiene fecha. Programalo o publicalo cuando el texto esté listo.
          </Banner>
        ) : null}

        {mode === 'edit' && editable ? (
          <EditForm post={post} account={account} onDone={() => onModeChange('view')} />
        ) : (
          <>
            <dl className={styles.dl}>
              <div>
                <dt>Red</dt>
                <dd>
                  <NetworkChip platform={post.platform} size="sm" />
                </dd>
              </div>
              <div>
                <dt>Cuenta</dt>
                <dd>
                  {accountLabel(post, accounts)}
                  {/* Already out: the state of the account today changes nothing for this post. */}
                  {accountStatus && account?.status !== 'connected' && post.status !== 'PUBLISHED' ? (
                    <Badge tone={accountStatus.tone} size="sm" dot>
                      {accountStatus.label}
                    </Badge>
                  ) : null}
                </dd>
              </div>
              {tiktok ? (
                <>
                  <div>
                    <dt>Quién puede verlo</dt>
                    <dd>{tiktok.privacy}</dd>
                  </div>
                  <div>
                    <dt>Otros pueden</dt>
                    <dd>{tiktok.allowed}</dd>
                  </div>
                  {tiktok.commercial ? (
                    <div>
                      <dt>Contenido comercial</dt>
                      <dd>{tiktok.commercial}</dd>
                    </div>
                  ) : null}
                </>
              ) : post.platform === 'TIKTOK' ? (
                <div>
                  <dt>Quién puede verlo</dt>
                  <dd>
                    <span className="subtle">{post.status === 'DRAFT' ? 'Se elige al publicar' : 'Sin elegir'}</span>
                  </dd>
                </div>
              ) : null}
              <div>
                <dt>{post.status === 'PUBLISHED' ? 'Publicado' : 'Fecha'}</dt>
                <dd>
                  {post.status === 'DRAFT' ? (
                    <span className="subtle">Sin fecha</span>
                  ) : (
                    <>
                      <Num>{formatDateTime(post.publish_at)}</Num> <span className="subtle num">{formatTimeZone(new Date(post.publish_at))}</span>
                    </>
                  )}
                </dd>
              </div>
            </dl>

            <div className={styles.dtext}>
              <div className={styles.dtextHead}>
                <span className="t-label">Texto</span>
                {seoPending(post) ? (
                  <Badge tone="outline" size="sm" icon="sparkles">
                    Generando texto…
                  </Badge>
                ) : origin === 'ai' ? (
                  <Badge tone="outline" size="sm" icon="sparkles">
                    Sugerido por IA
                  </Badge>
                ) : origin === 'edited' ? (
                  <Badge tone="outline" size="sm">
                    Editado por vos
                  </Badge>
                ) : null}
              </div>
              {post.caption ? (
                <p className={styles.dcaption}>{post.caption}</p>
              ) : seoPending(post) ? (
                <div aria-busy="true" aria-label="Generando texto">
                  <Skeleton width="92%" height={10} />
                  <Skeleton width="64%" height={10} style={{ marginTop: 6 }} />
                </div>
              ) : (
                <p className="subtle">Sin texto.</p>
              )}
              {post.hashtags.length > 0 ? <p className="t-small muted">{formatHashtags(post.hashtags)}</p> : null}
              {post.caption || post.hashtags.length > 0 ? (
                <p className="t-label subtle num">
                  {formatNumber(textLength(post.caption, post.hashtags))} / {formatNumber(account?.limits.caption_max_chars ?? 2200)} caracteres
                </p>
              ) : null}
            </div>

            {siblings.length > 0 ? (
              <div className={styles.siblings}>
                <span className="t-label">El mismo clip en otras redes</span>
                {siblings.map((sibling) => (
                  <button key={sibling.id} type="button" className={styles.sibling} onClick={() => actions.open(sibling)}>
                    <NetworkChip platform={sibling.platform} size="sm" />
                    <StatusBadge status={sibling.status} size="sm" unconfirmed={mayBeOut(sibling)} />
                  </button>
                ))}
              </div>
            ) : null}
          </>
        )}
      </div>

      {mode === 'edit' && editable ? null : (
        <div className={styles.detailFoot}>
          <div className={styles.detailActions}>
            {post.status === 'PUBLISHED' && post.post_url ? (
              <Button variant="primary" href={post.post_url} external iconRight="external">
                Ver publicación
              </Button>
            ) : null}
            {post.status === 'DRAFT' ? (
              <Button variant="primary" iconLeft="send" onClick={() => actions.publish(post.video_clip, post.platform, post.id)} {...actions.publishGate}>
                Publicar o programar
              </Button>
            ) : null}
            {editable ? (
              <Button iconLeft="edit" onClick={() => onModeChange('edit')} {...actions.publishGate}>
                {post.status === 'SCHEDULED' ? 'Editar y reprogramar' : 'Editar texto'}
              </Button>
            ) : null}
            {failed && reconnect ? (
              <Button variant="primary" iconLeft="link" onClick={() => actions.reconnect(post.platform)} {...actions.connectGate}>
                Reconectar
              </Button>
            ) : null}
            {failed || stuck ? (
              <Button
                variant={failed && !reconnect ? 'primary' : 'secondary'}
                iconLeft="retry"
                loading={busy}
                disabled={reconnect}
                onClick={() => actions.retry(post)}
                {...(reconnect ? {} : actions.publishGate)}
              >
                Reintentar
              </Button>
            ) : null}
          </div>
          {/* Published and no link yet: the network confirms it later (a sweep fills `post_url`, up to 48 h), and
              TikTok never gives the link of a private video (it stays «pending» there until its author makes it public). */}
          {post.status === 'PUBLISHED' && !post.post_url && noLinkNote ? <p className="t-small subtle">{noLinkNote}</p> : null}
          {failed && reconnect ? (
            <p className="t-small subtle">
              Reintentar se habilita cuando reconectes la cuenta de {noun}. Editar y Reprogramar ya no están:{' '}
              {/* Disconnecting a network fails what was going out on it, also what was scheduled for later. */}
              {post.error_code === 'account_not_connected' ? `la publicación falló porque la cuenta de ${noun} se desconectó.` : 'pasó la hora de salida.'}
            </p>
          ) : null}
          {post.status === 'QUEUED' || post.status === 'PROCESSING' ? (
            <p className="t-small subtle">
              {post.status === 'QUEUED' ? `Está en la cola de ${network.shortName}. ` : `Se está publicando en ${network.shortName}. `}
              Esta pantalla se actualiza sola.
            </p>
          ) : null}
          {isCancellable(post) ? (
            <Button variant="ghost" size="sm" className={styles.cancelBtn} onClick={() => actions.askCancel(post)} {...actions.publishGate}>
              {post.status === 'DRAFT' ? 'Borrar el borrador' : 'Cancelar publicación'}
            </Button>
          ) : null}
        </div>
      )}
    </div>
  );
}
