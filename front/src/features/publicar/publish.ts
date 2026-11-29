import type { Platform } from '@/api/contracts/common';
import type { Clip } from '@/api/contracts/projects';
import type { CreatePostInput, ScheduledPost, SocialAccount, TikTokOptions, TikTokPrivacy, UpdatePostRequest } from '@/api/contracts/social';
import { formatDuration, formatNumber, formatTime } from '@/lib/format';
import { NETWORK_NOUN, addDays, shortDay, textLength } from './posts';

/** Clip id + network: one publication. */
export type PairKey = `${string}|${Platform}`;
export const pairKey = (clipId: string, platform: Platform): PairKey => `${clipId}|${platform}`;

/** What the panel needs to know about each clip. */
export interface PanelClip {
  id: string;
  title: string;
  duration: number;
  /** "9:16": comes from the project. */
  aspectRatio: string;
  projectId: string;
  projectTitle: string;
  resolution?: string;
  /** Rendered and ready to go out. */
  ready: boolean;
  /** The project paid for the AI text. */
  seo: boolean;
}

export const clipDuration = (clip: Pick<Clip, 'start_time' | 'end_time'>): number => Math.max(0, clip.end_time - clip.start_time);

export interface TextValue {
  caption: string;
  hashtags: string[];
}

export interface TikTokForm {
  /** Empty until the user chooses: TikTok does not allow a default. */
  privacy: TikTokPrivacy | '';
  comment: boolean;
  duet: boolean;
  stitch: boolean;
  /** "Divulgar contenido comercial". */
  disclose: boolean;
  brandOrganic: boolean;
  brandedContent: boolean;
}

export const EMPTY_TIKTOK: TikTokForm = { privacy: '', comment: false, duet: false, stitch: false, disclose: false, brandOrganic: false, brandedContent: false };

export function tiktokOptions(form: TikTokForm, account: SocialAccount | undefined): TikTokOptions | undefined {
  if (!form.privacy) return undefined;
  const limits = account?.tiktok;
  return {
    privacy_level: form.privacy,
    allow_comment: form.comment && !limits?.comment_disabled,
    allow_duet: form.duet && !limits?.duet_disabled,
    allow_stitch: form.stitch && !limits?.stitch_disabled,
    brand_organic: form.disclose && form.brandOrganic,
    branded_content: form.disclose && form.brandedContent,
  };
}

/* ── When ────────────────────────────────────────────────────────────────── */

export type WhenMode = 'now' | 'later';
export type SpreadMode = 'together' | 'daily';

/** Date of each clip, in order. Null: now. "Uno por día" puts each clip a day after the previous one, at the same time. */
export function scheduleFor(order: string[], when: WhenMode, start: Date | null, spread: SpreadMode): Map<string, Date | null> {
  const dates = new Map<string, Date | null>();
  order.forEach((clipId, index) => {
    if (when === 'now' || !start) dates.set(clipId, null);
    else dates.set(clipId, spread === 'daily' ? addDays(start, index) : new Date(start));
  });
  return dates;
}

/* ── Requirements of each network ────────────────────────────────────────── */

export type RequirementKey = 'format' | 'duration' | 'text' | 'hashtags' | 'privacy' | 'disclosure';

export interface Requirement {
  key: RequirementKey;
  ok: boolean;
  /** Short fact for "Ya cumple: …". */
  met: string;
  /** What is missing, to complete "N de M requisitos · …". */
  missing: string;
  /** For the footer: "Elegí la privacidad de TikTok". */
  action: string;
  /** A broken limit (red) rather than something still to choose (amber). */
  severe: boolean;
}

export interface NetworkCheck {
  platform: Platform;
  requirements: Requirement[];
  passed: number;
  total: number;
  ok: boolean;
  /** First requirement that fails. */
  failing?: Requirement;
  /** Characters over the limit, in the worst clip. */
  overBy: number;
}

export interface CheckInput {
  platform: Platform;
  account: SocialAccount | undefined;
  clips: PanelClip[];
  /** Text of each clip for this network. */
  textOf: (clipId: string) => TextValue;
  tiktok: TikTokForm;
}

/** "formato 16:9", with a note (never a blocker) when the network takes it but recommends another: the first of its list. */
function formatMet(noun: string, accepted: string[], clips: PanelClip[]): string {
  const recommended = accepted[0] ?? '9:16';
  const other = clips.find((clip) => clip.aspectRatio !== recommended);
  if (!other) return `formato ${clips[0]?.aspectRatio ?? recommended}`;
  const bands = other.aspectRatio === '16:9' && recommended === '9:16' ? ': en horizontal se ve con bandas' : '';
  return `formato ${other.aspectRatio} (${noun} recomienda ${recommended}${bands})`;
}

/** The short list of what the clip must meet for one network (map E1.5). TikTok's privacy counts as a requirement. */
export function checkNetwork({ platform, account, clips, textOf, tiktok }: CheckInput): NetworkCheck {
  const noun = NETWORK_NOUN[platform];
  const many = clips.length > 1;
  const limits = account?.limits ?? { caption_max_chars: 2200, hashtags_max: 30, max_duration_seconds: 600, aspect_ratios: ['9:16'] };
  const requirements: Requirement[] = [];

  // "9:16, 1:1 o 16:9"
  const accepted = limits.aspect_ratios.join(', ').replace(/, ([^,]*)$/, ' o $1');
  const offFormat = clips.find((clip) => !limits.aspect_ratios.includes(clip.aspectRatio));
  requirements.push({
    key: 'format',
    ok: !offFormat,
    met: formatMet(noun, limits.aspect_ratios, clips),
    missing: offFormat ? `${many ? `«${offFormat.title}» está` : 'el clip está'} en ${offFormat.aspectRatio} y ${noun} pide ${accepted}` : '',
    action: `${noun} pide el formato ${accepted}`,
    severe: true,
  });

  const durations = clips.map((clip) => clip.duration);
  const longest = clips.reduce<PanelClip | undefined>((worst, clip) => (!worst || clip.duration > worst.duration ? clip : worst), undefined);
  const tooLong = longest && longest.duration > limits.max_duration_seconds ? longest : undefined;
  const max = formatDuration(limits.max_duration_seconds);
  requirements.push({
    key: 'duration',
    ok: !tooLong,
    met: many ? `de ${formatDuration(Math.min(...durations))} a ${formatDuration(Math.max(...durations))}, máximo ${max}` : `${formatDuration(durations[0] ?? 0)} de ${max}`,
    // Rounded up, as the backend says it (scheduled_posts._check_duration): 180.4 s over a 3:00 limit is
    // «3:01», never «dura 3:00 y acepta hasta 3:00».
    missing: tooLong ? `${many ? `«${tooLong.title}» dura` : 'el clip dura'} ${formatDuration(Math.ceil(tooLong.duration))} y ${noun} acepta hasta ${max}` : '',
    action: `${many && tooLong ? `«${tooLong.title}» dura` : 'El clip dura'} más de lo que acepta ${noun} (${max})`,
    severe: true,
  });

  const lengths = clips.map((clip) => {
    const text = textOf(clip.id);
    return { clip, length: textLength(text.caption, text.hashtags), tags: text.hashtags.length };
  });
  const longestText = lengths.reduce<(typeof lengths)[number] | undefined>((worst, item) => (!worst || item.length > worst.length ? item : worst), undefined);
  const overBy = Math.max(0, (longestText?.length ?? 0) - limits.caption_max_chars);
  requirements.push({
    key: 'text',
    ok: overBy === 0,
    met: many ? `textos dentro de ${formatNumber(limits.caption_max_chars)} caracteres` : `${formatNumber(longestText?.length ?? 0)} de ${formatNumber(limits.caption_max_chars)} caracteres`,
    missing: many && longestText ? `el texto de «${longestText.clip.title}» se pasa del límite` : 'el texto se pasa del límite',
    action: `Acortá el texto de ${noun}: ${overBy === 1 ? 'sobra' : 'sobran'} ${formatNumber(overBy)}`,
    severe: true,
  });

  const mostTags = lengths.reduce((most, item) => Math.max(most, item.tags), 0);
  // TikTok's fourth requirement is the privacy: its hashtag limit only shows up when it is broken.
  if (platform !== 'TIKTOK' || mostTags > limits.hashtags_max) {
    requirements.push({
      key: 'hashtags',
      ok: mostTags <= limits.hashtags_max,
      met: `${formatNumber(mostTags)} de ${formatNumber(limits.hashtags_max)} hashtags`,
      missing: `hay más de ${formatNumber(limits.hashtags_max)} hashtags`,
      action: `Quitá hashtags de ${noun}: acepta hasta ${formatNumber(limits.hashtags_max)}`,
      severe: true,
    });
  }

  if (platform === 'TIKTOK') {
    requirements.push({
      key: 'privacy',
      ok: Boolean(tiktok.privacy),
      met: 'privacidad elegida',
      missing: `falta elegir quién puede ver ${many ? 'los videos' : 'el video'}`,
      action: 'Elegí la privacidad de TikTok',
      severe: false,
    });
    if (tiktok.disclose) {
      // TikTok does not accept branded content that only its author can see.
      const privateBranded = tiktok.brandedContent && tiktok.privacy === 'SELF_ONLY';
      requirements.push({
        key: 'disclosure',
        ok: (tiktok.brandOrganic || tiktok.brandedContent) && !privateBranded,
        met: 'contenido comercial declarado',
        missing: privateBranded ? 'el contenido de marca no puede ser «Solo yo»' : 'falta elegir «Tu marca» o «Contenido de marca»',
        action: privateBranded ? 'El contenido de marca no puede ser «Solo yo»: cambiá la privacidad de TikTok' : 'Elegí «Tu marca» o «Contenido de marca» en TikTok',
        severe: privateBranded,
      });
    }
  }

  const passed = requirements.filter((item) => item.ok).length;
  return { platform, requirements, passed, total: requirements.length, ok: passed === requirements.length, failing: requirements.find((item) => !item.ok), overBy };
}

/* ── What gets sent ──────────────────────────────────────────────────────── */

export interface Pair {
  clipId: string;
  platform: Platform;
}

export interface Submission {
  /** Publications with no draft: created (in bulk when there are several). */
  creates: CreatePostInput[];
  /** Drafts that already exist: published or scheduled with PATCH, one by one. */
  updates: Array<Pair & { draft: ScheduledPost; request: UpdatePostRequest & { id: string } }>;
}

export interface SubmissionInput {
  /** What is left to send: every clip in every chosen network, minus what already went out. */
  pairs: Pair[];
  dates: Map<string, Date | null>;
  textOf: (clipId: string, platform: Platform) => TextValue;
  /** False while the pair has no text of its own (nobody wrote one and the AI one has not arrived): it is left to the backend. */
  hasText: (clipId: string, platform: Platform) => boolean;
  draftOf: (clipId: string, platform: Platform) => ScheduledPost | undefined;
  tiktok: TikTokOptions | undefined;
  /**
   * True for a pair the person agreed to send with no text after its AI text failed: it goes with
   * `allow_empty_text` (without it the backend answers 400 `post_text_missing`). Only those: on any
   * other pair it would let a text that fails later go out empty without asking.
   */
  allowEmptyText?: (clipId: string, platform: Platform) => boolean;
}

/** The post already has the AI's text (a caption or hashtags): what the person sees was written over it. */
export const hasAiText = (post: Pick<ScheduledPost, 'generated_caption' | 'generated_hashtags'>): boolean =>
  Boolean(post.generated_caption) || Boolean(post.generated_hashtags?.length);

export function buildSubmission({ pairs, dates, textOf, hasText, draftOf, tiktok, allowEmptyText }: SubmissionInput): Submission {
  const creates: CreatePostInput[] = [];
  const updates: Submission['updates'] = [];
  for (const { clipId, platform } of pairs) {
    const date = dates.get(clipId) ?? null;
    const publishAt = date ? date.toISOString() : null;
    const text = hasText(clipId, platform) ? { caption: textOf(clipId, platform).caption, hashtags: textOf(clipId, platform).hashtags } : {};
    const extra = {
      ...(platform === 'TIKTOK' && tiktok ? { tiktok } : {}),
      ...(allowEmptyText?.(clipId, platform) ? { allow_empty_text: true } : {}),
    };
    const draft = draftOf(clipId, platform);
    // The panel showed this text over the draft's AI text: an empty caption or hashtags removes the AI's
    // (the backend's `caption_cleared`, `hashtags_cleared`) instead of falling back to it (rehearsal 8).
    // The same when the AI text is still on its way (`seo_status: 'pending'`): the person's text went out as the
    // screen showed it, and a part they left empty must not be filled by a text that lands afterwards (review of #222).
    const overAi = 'caption' in text && draft && (hasAiText(draft) || draft.seo_status === 'pending') ? { replaces_ai_text: true } : {};
    if (draft) updates.push({ clipId, platform, draft, request: { id: draft.id, publish_at: publishAt, ...text, ...overAi, ...extra } });
    else creates.push({ video_clip: clipId, platform, publish_at: publishAt, ...text, ...extra });
  }
  return { creates, updates };
}

/* ── What happened ───────────────────────────────────────────────────────── */

export interface PairFailure extends Pair {
  /** Readable reason, as the API gave it. */
  message: string;
}

export interface Outcome {
  title: string;
  detail: string;
  /** Something went out and something did not. */
  partial: boolean;
}

/**
 * The result of a publish attempt, network by network: "Salió en TikTok; Instagram falló".
 * `sent` holds everything that went out since the panel opened, `failures` what the last attempt left behind.
 */
export function outcomeSummary({
  platforms,
  clips,
  sent,
  failures,
  when,
}: {
  platforms: Platform[];
  clips: Array<Pick<PanelClip, 'id'>>;
  sent: PairKey[];
  failures: PairFailure[];
  when: WhenMode;
}): Outcome {
  const many = clips.length > 1;
  const sentOf = (platform: Platform) => clips.filter((clip) => sent.includes(pairKey(clip.id, platform))).length;
  const went = platforms.filter((platform) => sentOf(platform) > 0);
  const failed = platforms.filter((platform) => failures.some((item) => item.platform === platform));
  const reasons = failed.map((platform) => {
    const own = failures.filter((item) => item.platform === platform);
    const count = many ? ` (${formatNumber(own.length)} de ${formatNumber(clips.length)} clips)` : '';
    return `${NETWORK_NOUN[platform]}${count}: ${own[0]?.message ?? ''}`;
  });
  const done = when === 'now' ? (many ? 'Salieron' : 'Salió') : many ? 'Quedaron programados' : 'Quedó programado';
  const wentText = went
    .map((platform) => (many ? `${NETWORK_NOUN[platform]} (${formatNumber(sentOf(platform))} de ${formatNumber(clips.length)})` : NETWORK_NOUN[platform]))
    .join(', ');
  if (failed.length === 0) return { title: `${done} en ${wentText}`, detail: '', partial: false };
  const failedText = `${joinNetworks(failed)} ${failed.length > 1 ? 'fallaron' : 'falló'}`;
  if (went.length === 0) {
    return { title: `No pudimos ${when === 'now' ? 'publicar' : 'programar'} en ${joinNetworks(failed)}`, detail: reasons.join(' '), partial: false };
  }
  return {
    title: `${done} en ${wentText}; ${failedText}`,
    detail: `${reasons.join(' ')} Lo que ya salió no se vuelve a enviar: corregí y probá de nuevo solo lo que falta.`,
    partial: true,
  };
}

/* ── Calendar clashes ────────────────────────────────────────────────────── */

export interface Clash {
  at: Date;
  platform: Platform;
  /** Title of the publication that is already scheduled at that time. */
  title: string;
  /** It is the same clip: it would go out twice. */
  sameClip: boolean;
}

/** Scheduled publications of the workspace that go out in the same network at the same minute as one of the new ones (the same clip included). */
export function findClashes(dates: Map<string, Date | null>, platforms: Platform[], scheduled: ScheduledPost[]): Clash[] {
  const clashes: Clash[] = [];
  for (const [clipId, date] of dates) {
    if (!date) continue;
    const minute = Math.floor(date.getTime() / 60_000);
    for (const post of scheduled) {
      if (post.status !== 'SCHEDULED' || !platforms.includes(post.platform)) continue;
      if (Math.floor(new Date(post.publish_at).getTime() / 60_000) !== minute) continue;
      const sameClip = post.video_clip === clipId;
      if (clashes.some((clash) => clash.platform === post.platform && clash.at.getTime() === date.getTime() && clash.sameClip === sameClip)) continue;
      clashes.push({ at: date, platform: post.platform, title: post.clip.title, sameClip });
    }
  }
  return clashes;
}

/** "25 – 27 nov 2026, 18:00" for the footer of several clips; one date when they all go together. */
export function scheduleSummary(dates: Array<Date | null>): string {
  const real = dates.filter((date): date is Date => Boolean(date)).sort((a, b) => a.getTime() - b.getTime());
  const first = real[0];
  const last = real[real.length - 1];
  if (!first || !last) return 'ahora';
  const time = formatTime(first);
  const day = (date: Date) => shortDay(date).slice(4);
  if (first.getTime() === last.getTime() || real.length === 1) return `${day(first)} ${first.getFullYear()}, ${time}`;
  if (first.getMonth() === last.getMonth()) return `${first.getDate()} – ${day(last)} ${last.getFullYear()}, ${time}`;
  return `${day(first)} – ${day(last)} ${last.getFullYear()}, ${time}`;
}

/** "TikTok e Instagram", "TikTok, Instagram y YouTube" */
export function joinNetworks(platforms: Platform[]): string {
  const names = platforms.map((platform) => NETWORK_NOUN[platform]);
  if (names.length <= 1) return names[0] ?? '';
  const last = names[names.length - 1] as string;
  const joiner = /^(i|hi)/i.test(last) ? 'e' : 'y';
  return `${names.slice(0, -1).join(', ')} ${joiner} ${last}`;
}
