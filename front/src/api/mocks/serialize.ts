import type { Subscription, Transaction, Wallet } from '../contracts/billing';
import type { Role } from '../contracts/common';
import type { Clip, Project, ProjectListItem } from '../contracts/projects';
import type { ScheduledPost } from '../contracts/social';
import type { Me } from '../contracts/users';
import type { Member } from '../contracts/workspaces';
import { workspaceDay, type MockClip, type MockDb, type MockMember, type MockPost, type MockProject, type MockTransaction, type MockUser, type MockWorkspace } from './db';
import { dec } from './http';
import { generateTranscript, PRICING } from './seed';
import { renderSeconds, rerenderClips } from './rerender';
import { roleIn, walletOf } from './sim';
import { styleOutdated } from './style';

/** Wire types: what goes on the network (decimals as strings), i.e. the *input* of the zod schemas. */
type Wire<T> = { [K in keyof T]: T[K] extends number ? number | string : T[K] extends number | null ? number | string | null : T[K] };

export function serializeClip(db: MockDb, clip: MockClip): Clip {
  const { _renderFails, _renderedStyle, ...rest } = clip;
  void _renderFails;
  void _renderedStyle;
  const project = db.projects.find((item) => item.id === clip.project);
  // As VideoClipSerializer.get_preview_url: a rendered clip with a file has a link to play it. There is no
  // real media in the mocks: a `mock:` URL, which <VideoPlayer> shows as its placeholder frame.
  const rendered = (clip.status === 'completed' || clip.status === 'published') && Boolean(clip.s3_object_key);
  return {
    ...rest,
    preview_url: clip.preview_url ?? (rendered ? `mock://clips/${clip.id}.mp4` : null),
    style_outdated: project ? styleOutdated(project, clip, db.brandKits) : false,
    posts: db.posts
      .filter((post) => post.video_clip === clip.id)
      .map((post) => ({ id: post.id, platform: post.platform, status: post.status, publish_at: post.publish_at })),
  };
}

/**
 * A row of the list, as VideoProjectListSerializer: the project without `transcript_data`, `ai_rationale_log`
 * and `metadata.full_text`.
 */
export function serializeProjectRow(db: MockDb, project: MockProject): ProjectListItem {
  const { transcript_data: _transcript, ai_rationale_log: _log, rerender: _rerender, metadata, ...row } = serializeProject(db, project, { full: false });
  void _rerender;
  void _transcript;
  void _log;
  const { full_text: _text, ...rest } = metadata;
  void _text;
  return { ...row, metadata: rest };
}

/** `full` adds the transcript (detail); without it, the project as a creation or an update answers it. */
export function serializeProject(db: MockDb, project: MockProject, { full }: { full: boolean }): Project {
  const { _sim, _transcriptSeed, _reservations, _paidRender, clips, ...rest } = project;
  void _sim;
  void _paidRender;
  void _reservations;
  const duration = project.duration_seconds ?? 0;
  const serialized = clips.map((clip) => ({ ...serializeClip(db, clip), style_outdated: styleOutdated(project, clip, db.brandKits) }));
  return {
    ...rest,
    clips: serialized,
    // As VideoProjectSerializer: from the clips it already serialized.
    render_outdated: serialized.some((clip) => clip.style_outdated),
    // As VideoProjectSerializer.get_rerender: what the rerender handler would render now.
    rerender: { clip_ids: rerenderClips(project).map((clip) => clip.id), seconds: renderSeconds(rerenderClips(project)) },
    transcript_data: full && _transcriptSeed !== null ? generateTranscript(_transcriptSeed, duration) : null,
  };
}

export function serializePost(post: MockPost): ScheduledPost {
  const { workspace, _sim, _cleared, ...rest } = post;
  void workspace;
  void _sim;
  void _cleared;
  return rest;
}

export function serializeTransaction(transaction: MockTransaction): Wire<Transaction> {
  const { workspace, ...rest } = transaction;
  void workspace;
  return {
    ...rest,
    amount: dec(transaction.amount, 10),
    reserved_amount: transaction.reserved_amount === null ? null : dec(transaction.reserved_amount, 10),
  };
}

/**
 * When a row last moved the balance (the backend's MOVED_AT): a charge or a return when it was settled, an open
 * reservation or a purchase when it was made. The list, its month, its totals and the usage chart use it.
 */
export function movedAt(transaction: MockTransaction): string {
  return transaction.settled_at ?? transaction.created_at;
}

export function serializeWallet(db: MockDb, workspaceId: string, now: number): Wire<Omit<Wallet, 'reservations'>> & { reservations: unknown[] } {
  const wallet = walletOf(db, workspaceId);
  // This month in the workspace's time zone, by when each charge was charged (like the backend).
  const month = workspaceDay(now).slice(0, 7);
  const transactions = db.transactions.filter((item) => item.workspace === workspaceId);
  const spent = transactions
    .filter((item) => item.transaction_type === 'SPEND' && item.status === 'COMPLETED' && workspaceDay(movedAt(item)).startsWith(month))
    .reduce((sum, item) => sum + item.amount, 0);
  const plan = planOf(db, workspaceId);
  // "Below what an average video costs": 20 minutes at 720p with the plan's discount.
  const threshold = 1200 * PRICING.base_cost_per_second_720p * (1 - (plan?.base_discount_rate ?? 0));
  return {
    id: wallet.id,
    workspace: wallet.workspace,
    available_balance: dec(wallet.available_balance, 10),
    reserved_balance: dec(wallet.reserved_balance, 10),
    updated_at: wallet.updated_at,
    spent_this_month: dec(spent),
    low_balance_threshold: dec(threshold),
    // Newest first, like the backend.
    reservations: transactions
      .filter((item) => item.status === 'RESERVED')
      .sort((a, b) => b.created_at.localeCompare(a.created_at))
      .map((item) => ({
        transaction_id: item.id,
        project_id: item.project?.id ?? null,
        project_title: item.project?.title ?? null,
        amount: dec(item.amount),
        created_at: item.created_at,
      })),
  };
}

export function planOf(db: MockDb, workspaceId: string) {
  const workspace = db.workspaces.find((item) => item.id === workspaceId);
  return db.plans.find((plan) => plan.id === workspace?.subscription_plan) ?? null;
}

export function serializeSubscription(db: MockDb, workspace: MockWorkspace): Subscription {
  const plan = planOf(db, workspace.id);
  if (!plan) throw new Error('Workspace sin plan');
  const pending = workspace.pending_plan ? db.plans.find((item) => item.id === workspace.pending_plan?.id) : null;
  return {
    plan,
    status: 'active',
    renews_at: workspace.renews_at,
    pending_plan: pending && workspace.pending_plan ? { id: pending.id, name: pending.name, effective_at: workspace.pending_plan.effective_at } : null,
    pending_payment: pendingPlanPayment(db, workspace),
  };
}

const CHECKOUT_TTL_MS = 24 * 3600 * 1000;

/** The plan payment the workspace waits for, like the backend's (no checkout URL). */
function pendingPlanPayment(db: MockDb, workspace: MockWorkspace): Subscription['pending_payment'] {
  const payment = db.purchases.find((item) => item.workspace === workspace.id && item.status === 'pending' && item.plan_id);
  const plan = payment ? db.plans.find((item) => item.id === payment.plan_id) : null;
  if (!payment || !plan) return null;
  // The mock's checkouts open with the payment and live 24 h, the backend's default.
  const expiresAt = new Date(new Date(payment.created_at).getTime() + CHECKOUT_TTL_MS).toISOString();
  return { id: payment.id, plan_id: plan.id, plan_name: plan.name, expires_at: payment.checkout_url ? expiresAt : null };
}

export function workspacesOf(db: MockDb, userId: string): Array<{ workspace: MockWorkspace; role: Role }> {
  return db.workspaces
    .map((workspace) => ({ workspace, role: roleIn(db, workspace.id, userId) }))
    .filter((item): item is { workspace: MockWorkspace; role: Role } => item.role !== null);
}

export function serializeMe(db: MockDb, user: MockUser): Wire<Me> {
  const mine = workspacesOf(db, user.id);
  const active = mine.find((item) => item.workspace.id === user.active_workspace_id) ?? mine[0] ?? null;
  const activeId = active?.workspace.id ?? null;
  const { notification_preferences, ...profile } = user;
  void notification_preferences;
  return {
    ...profile,
    active_workspace_id: activeId,
    onboarding: {
      has_project: db.projects.some((project) => project.workspace === activeId),
      has_brand_kit: db.brandKits.some((kit) => kit.workspace === activeId),
      has_social_account: db.socialAccounts.some((account) => account.workspace === activeId && account.status === 'connected'),
      has_invited_member: db.members.filter((member) => member.workspace === activeId).length > 1,
    },
    workspaces: mine.map(({ workspace, role }) => {
      const plan = planOf(db, workspace.id);
      return {
        id: workspace.id,
        name: workspace.name,
        role,
        plan: plan ? { id: plan.id, name: plan.name } : null,
        available_balance: walletOf(db, workspace.id).available_balance,
      };
    }),
  };
}

export function serializeMember(db: MockDb, member: MockMember): Member {
  const workspace = db.workspaces.find((item) => item.id === member.workspace);
  const user = member.user ? db.users.find((item) => item.id === member.user) : null;
  const inviter = member.invited_by ? db.users.find((item) => item.id === member.invited_by) : null;
  return {
    id: member.id,
    user: user ? { id: user.id, name: user.name, email: user.email } : null,
    email: member.email,
    role: workspace && member.user && workspace.owner === member.user ? 'owner' : member.role,
    status: member.status,
    joined_at: member.joined_at,
    invited_by: inviter ? { id: inviter.id, name: inviter.name } : null,
  };
}

export function serializeWorkspace(db: MockDb, workspace: MockWorkspace, userId: string) {
  return {
    id: workspace.id,
    name: workspace.name,
    owner: workspace.owner,
    subscription_plan: workspace.subscription_plan,
    created_at: workspace.created_at,
    role: roleIn(db, workspace.id, userId) ?? undefined,
  };
}
