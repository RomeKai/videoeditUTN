import type { MockClip, MockProject } from './db';

/**
 * The clips a rerender of the project renders (project_summary.rerender_clips in the backend): a whole video is
 * its one clip; a clips project, the clips it delivered or failed and the drafts a render paid for and never
 * delivered (here, the ones still queued), never a suggested draft. The `rerender` field of the project and the
 * rerender handler read this one rule.
 */
export function rerenderClips(project: MockProject): MockClip[] {
  return project.project_type === 'single_edit' ? project.clips : project.clips.filter((clip) => clip.status !== 'draft' || clip.render_queued);
}

/** The seconds a paid render of `clips` prices (`render_seconds` in the backend). */
export function renderSeconds(clips: ReadonlyArray<Pick<MockClip, 'start_time' | 'end_time'>>): number {
  return Math.round(clips.reduce((sum, clip) => sum + Math.max(0, clip.end_time - clip.start_time), 0) * 1000) / 1000;
}
