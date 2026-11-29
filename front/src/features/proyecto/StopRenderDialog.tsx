'use client';

import type { Project } from '@/api/contracts/projects';
import { ApiError } from '@/api/errors';
import { useStopRender } from '@/api/hooks';
import { ConfirmDialog } from '@/dialogs';
import { errorMessage } from '@/lib/error-messages';
import { formatTokens, plural } from '@/lib/format';
import { useToast } from '@/ui';
import { isWholeVideo } from './model';

export interface StopRenderDialogProps {
  open: boolean;
  onClose: () => void;
  project: Pick<Project, 'id' | 'clips' | 'project_type' | 'metadata'>;
}

type StopResult = { stopped: number; finishing: number; refunded: number; refund_pending: number };

/** Clips of the render that still wait for a worker: the ones a stop takes out. */
export function queuedClips(project: Pick<Project, 'clips'>): number {
  return project.clips.filter((clip) => clip.status === 'draft' && clip.render_queued).length;
}

/**
 * Why «Detener render» can do nothing for this project now (the button is shown disabled with it), or
 * null when it can:
 * - the first render of a whole video is paid by its creation, together with the processing, all or
 *   nothing: the backend refuses to stop it (409 `whole_video_first_render`);
 * - nothing waits in the queue: what is rendering finishes and is charged.
 */
export function stopRenderBlocked(project: Pick<Project, 'clips' | 'project_type' | 'metadata' | 'cost'>): string | null {
  const whole = isWholeVideo(project);
  if (whole && project.cost?.state === 'reserved') return 'El primer render del video completo no se puede detener: ya está pago con la creación del proyecto';
  if (queuedClips(project) > 0) return null;
  return whole ? 'El video ya se está renderizando: termina y se cobra' : 'Los clips ya se están renderizando: terminan y se cobran';
}

/** What the stop did, in one sentence (the toast): what stopped, what still finishes, and the tokens. */
export function stopRenderSummary(result: StopResult, wholeVideo = false): string {
  if (wholeVideo) {
    if (result.stopped === 0) return 'El video ya se estaba renderizando: termina y se cobra.';
    return result.refunded > 0 ? `Detuviste el render del video. Te devolvimos ${formatTokens(result.refunded)}.` : 'Detuviste el render del video.';
  }
  const finishing =
    result.finishing > 0
      ? result.finishing === 1
        ? ' El clip que ya se estaba renderizando termina y se cobra.'
        : ` Los ${result.finishing} clips que ya se estaban renderizando terminan y se cobran.`
      : '';
  if (result.stopped === 0) {
    return result.finishing > 0 ? `No había clips en cola para detener.${finishing}` : 'No había clips en cola para detener.';
  }
  const stopped = `Detuviste el render: ${plural(result.stopped, 'clip sin renderizar', 'clips sin renderizar')}.`;
  if (result.refunded > 0) return `${stopped} Te devolvimos ${formatTokens(result.refunded)}.${finishing}`;
  if (result.refund_pending > 0) return `${stopped}${finishing} Cuando termine te devolvemos unos ${formatTokens(result.refund_pending)}.`;
  return `${stopped}${finishing}`;
}

/**
 * «Detener render»: confirms before stopping. The clips that did not start stop and their tokens come
 * back; the ones a worker already took finish and are charged (the backend never cuts a render halfway).
 * A whole video has one clip: its texts talk about the video.
 */
export function StopRenderDialog({ open, onClose, project }: StopRenderDialogProps) {
  const toast = useToast();
  const stop = useStopRender(project.id);
  const whole = isWholeVideo(project);
  const queued = queuedClips(project);
  const rendering = project.clips.filter((clip) => clip.status === 'rendering').length;
  const close = () => {
    stop.reset();
    onClose();
  };
  const expected = stop.error instanceof ApiError && stop.error.code === 'not_rendering';
  return (
    <ConfirmDialog
      open={open}
      onClose={close}
      title="¿Detener el render?"
      confirmLabel="Detener render"
      cancelLabel="Seguir renderizando"
      tone="danger"
      loading={stop.isPending}
      error={stop.isError && !expected ? errorMessage(stop.error, 'No pudimos detener el render. Probá de nuevo.') : undefined}
      onConfirm={() =>
        stop.mutate(undefined, {
          onSuccess: (result) => {
            toast.success(stopRenderSummary(result, whole));
            onClose();
          },
          onError: (error) => {
            // It ended on its own (or someone else stopped it) before this click.
            if (error instanceof ApiError && error.code === 'not_rendering') {
              toast.show('El render ya había terminado.', { tone: 'info' });
              close();
            }
          },
        })
      }
    >
      {whole ? (
        <>
          <p>El video todavía no empezó a renderizarse: se detiene y te devolvemos los tokens de este render.</p>
          <p>Si ya tenías un video renderizado, queda ese. Si justo empezó a renderizarse, termina y se cobra.</p>
        </>
      ) : (
        <>
          <p>Los clips que todavía no empezaron a renderizarse se detienen y te devolvemos sus tokens.</p>
          <p>Los que ya se están renderizando terminan y se cobran.</p>
          <p className="t-small muted num">
            Ahora: {plural(queued, 'clip en cola', 'clips en cola')} y {plural(rendering, 'renderizándose', 'renderizándose')}.
          </p>
        </>
      )}
    </ConfirmDialog>
  );
}
