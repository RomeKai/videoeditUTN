import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { apiCall } from '@/api/client';
import { deleteClip } from '@/api/contracts/clips';
import { deleteProject } from '@/api/contracts/projects';
import { ApiError } from '@/api/errors';
import { errorMessage } from '@/lib/error-messages';
import { allowSlowScreens, db, editDb, renderScenario, startMockApi } from '@/testing';
import { DeleteProjectDialog } from './DeleteProjectDialog';

startMockApi();
allowSlowScreens();

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn(), refresh: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => '/proyectos',
  useSearchParams: () => new URLSearchParams(),
  useParams: () => ({}),
}));

/** A project of the scenario with a publication of one of its clips going out right now. */
function uploadingPost() {
  let target = { projectId: '', clipId: '', title: '' };
  editDb((data) => {
    const post = data.posts.find((item) => data.projects.some((project) => project.id === item.clip.project_id));
    if (!post) throw new Error('el escenario no tiene publicaciones');
    post.status = 'PROCESSING';
    const project = data.projects.find((item) => item.id === post.clip.project_id);
    target = { projectId: post.clip.project_id, clipId: post.video_clip, title: project?.title ?? '' };
  });
  return target;
}

describe('D4 · Borrar proyecto', () => {
  it('con una publicación subiéndose (409 `post_processing`) no borra y dice por qué, como al borrar el clip', async () => {
    const user = userEvent.setup();
    let target = { projectId: '', clipId: '', title: '' };
    const onDeleted = vi.fn();
    const Open = () => <DeleteProjectDialog open onClose={vi.fn()} project={{ id: target.projectId, title: target.title }} onDeleted={onDeleted} />;
    renderScenario(<Open />, {
      prepare: () => {
        target = uploadingPost();
      },
    });
    const dialog = await screen.findByRole('alertdialog', { name: `¿Borrar «${target.title}»?` });
    await user.click(within(dialog).getByRole('button', { name: 'Borrar proyecto' }));
    await waitFor(() => expect(dialog).toHaveTextContent('Una publicación de este proyecto se está subiendo: esperá a que termine para borrarlo.'));
    expect(dialog).not.toHaveTextContent('No pudimos borrar el proyecto.');
    expect(onDeleted).not.toHaveBeenCalled();
    expect(db().projects.some((project) => project.id === target.projectId)).toBe(true);

    // The clip's delete refuses the same way: same code, the server's sentence on screen.
    const [project, clip] = await Promise.all([
      apiCall(deleteProject, { params: { id: target.projectId } }).catch((error: unknown) => error as ApiError),
      apiCall(deleteClip, { params: { id: target.clipId } }).catch((error: unknown) => error as ApiError),
    ]);
    expect([(project as ApiError).status, (project as ApiError).code]).toEqual([409, 'post_processing']);
    expect([(clip as ApiError).status, (clip as ApiError).code]).toEqual([409, 'post_processing']);
    expect(errorMessage(clip, 'No pudimos borrar el clip.')).toBe('Una publicación de este clip se está subiendo: esperá a que termine para borrarlo.');
  });
});
