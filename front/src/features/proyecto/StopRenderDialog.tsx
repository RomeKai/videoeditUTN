'use client';

import type { Project } from '@/api/contracts/projects';
import { ApiError } from '@/api/errors';
import { useStopRender } from '@/api/hooks';
import { ConfirmDialog } from '@/dialogs';
import { errorMessage } from '@/lib/error-messages';
import { formatTokens, plural } from '@/lib/format';
import { useToast } from '@/ui';

export interface StopRenderDialogProps {
  open: boolean;
  onClose: () => void;
  project: Pick<Project, 'id' | 'clips'>;
}

/** What the stop did, in one sentence (the toast): what stopped, what still finishes, and the tokens. */
export function stopRenderSummary(result: { stopped: number; finishing: number; refunded: number; refund_pending: number }): string {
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
 */
export function StopRenderDialog({ open, onClose, project }: StopRenderDialogProps) {
  const toast = useToast();
  const stop = useStopRender(project.id);
  const queued = project.clips.filter((clip) => clip.status === 'draft' && clip.render_queued).length;
  const rendering = project.clips.filter((clip) => clip.status === 'rendering').length;
  const close = () => {
    stop.reset();
    onClose();
  };
  const ended = stop.error instanceof ApiError && stop.error.code === 'not_rendering';
  return (
    <ConfirmDialog
      open={open}
      onClose={close}
      title="¿Detener el render?"
      confirmLabel="Detener render"
      cancelLabel="Seguir renderizando"
      tone="danger"
      loading={stop.isPending}
      error={stop.isError && !ended ? errorMessage(stop.error, 'No pudimos detener el render. Probá de nuevo.') : undefined}
      onConfirm={() =>
        stop.mutate(undefined, {
          onSuccess: (result) => {
            toast.success(stopRenderSummary(result));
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
      <p>Los clips que todavía no empezaron a renderizarse se detienen y te devolvemos sus tokens.</p>
      <p>Los que ya se están renderizando terminan y se cobran.</p>
      <p className="t-small muted num">
        Ahora: {plural(queued, 'clip en cola', 'clips en cola')} y {plural(rendering, 'renderizándose', 'renderizándose')}.
      </p>
    </ConfirmDialog>
  );
}
