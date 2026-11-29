'use client';

import { useCallback, useRef, useState } from 'react';

export interface PlaybackRecovery {
  /** ok: playing what there is. refreshing: asking for a fresh link. failed: the fresh link did not play either. */
  state: 'ok' | 'refreshing' | 'failed';
  /** Changes when the player has to start again: use it as the player's `key`. */
  attempt: number;
  /** The link the last read brought, to play instead of the one the screen had; null until there is one. */
  src: string | null;
  /** For `<VideoPlayer onSourceError>`. */
  onSourceError: () => void;
  /** «Reintentar»: asks for a fresh link again and plays it. */
  retry: () => void;
}

/**
 * The link that plays a rendered clip is presigned and expires (an hour): a tab left open plays a dead link.
 * The first time the video fails, the clip is read again (`refresh`, which answers with its link as it is
 * now) and the player starts over with that link; if that one fails too, or the read fails, the screen says
 * so and offers «Reintentar» instead of asking again on its own.
 */
export function usePlaybackRecovery(refresh: () => Promise<string | null | undefined>): PlaybackRecovery {
  const [state, setState] = useState<PlaybackRecovery['state']>('ok');
  const [attempt, setAttempt] = useState(0);
  const [src, setSrc] = useState<string | null>(null);
  const refreshed = useRef(false);
  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;

  const run = useCallback(async () => {
    refreshed.current = true;
    setState('refreshing');
    try {
      const fresh = await refreshRef.current();
      // No link any more (the file is gone): nothing to play.
      if (!fresh) {
        setState('failed');
        return;
      }
      setSrc(fresh);
      setAttempt((current) => current + 1);
      setState('ok');
    } catch {
      setState('failed');
    }
  }, []);

  const onSourceError = useCallback(() => {
    if (refreshed.current) setState('failed');
    else void run();
  }, [run]);
  const retry = useCallback(() => void run(), [run]);

  return { state, attempt, src, onSourceError, retry };
}
