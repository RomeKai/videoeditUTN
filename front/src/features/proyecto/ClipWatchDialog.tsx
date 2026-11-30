'use client';

import type { Clip, Project } from '@/api/contracts/projects';
import { Banner, Button, Dialog, Icon, Spinner, VideoPlayer } from '@/ui';
import styles from './ClipWatchDialog.module.css';
import { clipDuration } from './model';
import { usePlaybackRecovery } from '@/lib/usePlaybackRecovery';

export interface ClipWatchDialogProps {
  /** The rendered clip to watch; null keeps the dialog closed. */
  clip: Clip | null;
  project: Pick<Project, 'aspect_ratio' | 'add_subtitles' | 'subtitle_color'>;
  onClose: () => void;
  /** Reads the clip again and answers with its link: it is presigned and may have expired while the tab was open. */
  onRefresh: (clip: Clip) => Promise<string | null | undefined>;
  onDownload?: (clip: Clip) => void;
  downloading?: boolean;
  onPublish?: (clip: Clip) => void;
  /** Why this person cannot publish (their role). */
  publishDisabledReason?: string;
}

function WatchBody({ clip, project, onRefresh }: { clip: Clip; project: ClipWatchDialogProps['project']; onRefresh: ClipWatchDialogProps['onRefresh'] }) {
  const recovery = usePlaybackRecovery(() => onRefresh(clip));
  if (recovery.state === 'failed') {
    return (
      <div className={`${styles.stage} ${styles.narrow}`}>
        <Banner
          tone="err"
          title="No pudimos reproducir el clip"
          action={
            <Button size="sm" variant="secondary" iconLeft="retry" onClick={recovery.retry}>
              Reintentar
            </Button>
          }
        >
          El enlace del video venció o el archivo no está disponible. Probá de nuevo o descargalo.
        </Banner>
      </div>
    );
  }
  if (recovery.state === 'refreshing') {
    return (
      <div className={styles.stage}>
        <p role="status" className={styles.wait}>
          <Spinner size={14} />
          Actualizando el enlace del video…
        </p>
      </div>
    );
  }
  return (
    <div className={styles.stage}>
      <VideoPlayer
        key={recovery.attempt}
        src={recovery.src ?? clip.preview_url}
        seed={clip.id}
        ratio={project.aspect_ratio}
        duration={clipDuration(clip)}
        captionColor={project.add_subtitles ? project.subtitle_color : undefined}
        label={`Reproductor: ${clip.title}`}
        size="large"
        fullscreen
        autoPlay
        onSourceError={recovery.onSourceError}
      />
    </div>
  );
}

/**
 * A rendered clip, big and with sound: it plays the file that already exists (`preview_url`), so it is
 * free and needs no render. Sized by the ratio of the project; the whole screen on phones.
 */
export function ClipWatchDialog({ clip, project, onClose, onRefresh, onDownload, downloading = false, onPublish, publishDisabledReason }: ClipWatchDialogProps) {
  return (
    <Dialog
      open={clip !== null}
      onClose={onClose}
      size="fit"
      title={`Clip: ${clip?.title ?? ''}`}
      footer={
        <>
          {/* The first focusable would be the big play button, which goes away as soon as the video plays. */}
          <Button variant="ghost" onClick={onClose} data-autofocus>
            Cerrar
          </Button>
          {clip && onDownload ? (
            <Button variant="secondary" iconLeft="download" loading={downloading} onClick={() => onDownload(clip)}>
              Descargar
            </Button>
          ) : null}
          {clip && onPublish ? (
            <Button variant="primary" iconLeft="send" onClick={() => onPublish(clip)} disabledReason={publishDisabledReason}>
              Publicar
            </Button>
          ) : null}
        </>
      }
    >
      {clip ? <WatchBody key={clip.id} clip={clip} project={project} onRefresh={onRefresh} /> : null}
    </Dialog>
  );
}

/** Over the thumbnail of a rendered clip: the whole picture opens it big. */
export function WatchThumbButton({ title, onClick }: { title: string; onClick: () => void }) {
  return (
    <button type="button" className={styles.thumbButton} aria-label={`Ver «${title}» en grande`} onClick={onClick}>
      <span aria-hidden="true">
        <Icon name="fullscreen" size={18} />
      </span>
    </button>
  );
}
