"""
Activity of a project (D1 › Actividad): who did what and its token movements,
newest first (``GET /api/v1/projects/<id>/activity/``).

There is no event log: the feed is read from what the backend already keeps.

- ``project_created``: ``created_at`` and ``uploaded_by`` of the project.
- ``prompt_applied``: ``metadata['pte']`` (its status), at the time of the
  last ``prompt_parse`` AIUsageRecord.
- ``review_ready``: a project that waits for the review or whose review was
  approved, at the time of the last successful ``selection`` AIUsageRecord.
- ``review_approved``: the approval's reservation (``metadata
  ['render_reservation_id']``): its time and who made it.
- ``tokens_reserved`` / ``tokens_charged`` / ``tokens_refunded``: every
  reservation (a SPEND Transaction) of the project: the ones linked to it
  (``Transaction.project``) and, for a row without a project (older than
  migration 0015 of payments, that 0016 could not link), the ones its metadata
  names (every ``*reservation_id`` key and ``replaced_reservation_ids``, the
  ones a later reservation replaced in its key). Only from the wallet of the
  project's workspace, and never one linked to another project. Reserved at
  ``created_at``, charged or returned at ``settled_at``. The reservation, its
  charge and its refund are items of ONE movement of the balance: each of the
  three says how the reservation ended in ``reservation_state``
  (``reserved``, ``charged``, ``partially_charged`` or ``refunded``), so the
  web app shows them as one group whose amounts add up to what the balance
  moved (a charged reservation is not a second charge; the part a partial
  charge gave back is not income). With every reservation in the feed, the
  groups add up to what the project moved the balance in all.
- ``render_finished``: one per render that closed, at the settlement of the
  reservation that paid it (the approval, the auto-render, a whole video's
  creation, «renderizar todo de nuevo», the render or the retry of a clip).
  What it says comes from how that render ended, which the close of the
  fan-out keeps in ``metadata['render_outcomes']`` (tasks/ingestion.py
  RENDER_OUTCOMES_KEY): the clips it was for, how many ended delivered, how
  many failed and how many kept the file they had. So an earlier «Terminó el
  render» stays when a later render fails. A render of the project says
  how many clips it left; the render of one clip names it («Terminó el
  render de «Clip»»). When the reservation ended returned whole, the render
  delivered nothing: the item says it could not be rendered and what came
  back, and that the clip the user had is still there when it is (a render
  of a delivered clip that failed gives it back,
  ``_restore_rerendered_clips``). When it was charged in part and none of its
  clips failed, a clip it could not generate got back the file it had: the
  item says so, like the bell. A render that closed before the outcomes were
  kept has none: the last one of a project that ended ``completed`` or
  ``partial`` is told from the clips the project has now (what the feed did
  before), an older one that was charged only says that it ended, and an
  older one that was returned is not told.
  A render someone stopped (``projects/{id}/render/stop/``; the outcome counts
  its ``stopped`` clips) says so, with who stopped it as its actor: «Render
  detenido: 3 clips sin renderizar. Te devolvimos 15 tokens.», plus what the
  clips that were already rendering gave. Never that it failed or just ended.
- ``project_failed``: ``pipeline_error_at``.
- ``post_scheduled`` / ``post_published`` / ``post_failed``: the
  ScheduledPosts of its clips (``created_at``, then ``updated_at``).

What a reservation paid for is read from the description the code writes
when it reserves (``Procesamiento: …``, ``Render de clip: …``…), else from
its metadata key, else from its category. The first reservation of the
processing is the creation's; a later one, a re-dispatch's. Its charge is
named after it too («Cobro por reintentar «Clip»»), so two charges of the
same amount say which is which.

Not kept anywhere, so never in the feed: renames (``project_renamed``),
clip edits and retries (``clip_edited``, ``clip_retried``) and who scheduled
a post.

At most MAX_ITEMS items. The movements of the balance go in first, each
group whole, in all the room but the EVENT_ROOM kept for the newest of the
other items: the cut drops the oldest of those, so the amounts still add up
to what the project moved. Only a project with more token items than fit
(dozens of paid renders) loses its oldest groups, whole.

Each item gets a stable id (uuid5 of the project, the kind and its source:
the reservation, for a ``render_finished``).
Five queries whatever the size of the project.
"""
import uuid
from decimal import Decimal
from typing import NamedTuple

from django.db.models import Max, Q

from apps.notifications.services import format_tokens
from apps.payments.models import Transaction
from apps.videos.models import AIUsageRecord, ScheduledPost, VideoClip, VideoProject

_NAMESPACE = uuid.UUID('6b0c9f8e-2a51-4c7e-9a43-1d5e8f0b7c21')
MAX_ITEMS = 200
# Room the newest items that are not token movements (a failure, a post) keep
# when the movements alone would fill MAX_ITEMS.
EVENT_ROOM = 20

# Where views_clips.py (REPLACED_RESERVATIONS_KEY) keeps the reservations a new
# one replaced in its key: a second clip render, a re-dispatch.
REPLACED_KEY = 'replaced_reservation_ids'


class _Purpose(NamedTuple):
    """What a reservation paid for: what its reservation and its charge are called."""

    reserved: str
    charged: str
    # It paid a render: what a partial charge gave back are the clips not generated.
    render: bool = False


# Each charge is called like its reservation: "Reserva por X" is charged as "Cobro por X".
_CREATION = _Purpose("Reserva por el procesamiento", "Cobro del procesamiento")
_REDISPATCH = _Purpose("Reserva por volver a procesar", "Cobro por volver a procesar")
_APPROVAL = _Purpose("Reserva por el render", "Cobro del render", True)
_AUTO_RENDER = _Purpose("Reserva por renderizar sin revisar", "Cobro por renderizar sin revisar", True)
_RERENDER = _Purpose("Reserva por renderizar todo de nuevo", "Cobro por renderizar todo de nuevo", True)
_CLIP_RENDER = _Purpose("Reserva por volver a renderizar", "Cobro por volver a renderizar", True)
_GENERIC = _Purpose("Reserva de tokens", "Cobro de tokens")
_PROCESSING = (_CREATION, _REDISPATCH)

# The description each reservation is written with (views.py, views_clips.py, tasks/ingestion.py).
_BY_DESCRIPTION = (
    ('Procesamiento: ', _CREATION),
    ('Render de los clips aprobados: ', _APPROVAL),
    ('Render automático: ', _AUTO_RENDER),
    ('Render con otro estilo: ', _RERENDER),
)
# Those of one clip end with its title: what the reservation and its charge are for.
_RETRY_PREFIX = 'Reintento de clip: '
_CLIP_DESCRIPTIONS = (
    ('Render de clip: ', "renderizar «{}»"),
    (_RETRY_PREFIX, "reintentar «{}»"),
)
# A row with another description (written by hand, or older): its metadata key, else its category.
_BY_KEY = {
    'reservation_id': _CREATION,
    'render_reservation_id': _APPROVAL,
    'auto_render_reservation_id': _AUTO_RENDER,
    'clip_render_reservation_id': _CLIP_RENDER,
}
# A render that does not say which one is called like the approval's: "the render".
_BY_CATEGORY = {
    Transaction.Category.PROJECT: _CREATION,
    Transaction.Category.RENDER: _APPROVAL,
}
# What moved the balance: a reservation still open, charged or returned.
_MOVED = (Transaction.Status.RESERVED, Transaction.Status.COMPLETED, Transaction.Status.FAILED)

PLATFORM_NAMES = dict(ScheduledPost.Platform.choices)

# Order of items with the same time, oldest first: a reservation right after
# what made it, a charge right after the render.
_ORDER = {
    'project_created': 0, 'prompt_applied': 1, 'review_ready': 2, 'review_approved': 3,
    'tokens_reserved': 4, 'render_finished': 5, 'tokens_charged': 6, 'project_failed': 7,
    'tokens_refunded': 8, 'post_scheduled': 9, 'post_published': 10, 'post_failed': 11,
}


def _plural(count, one, many):
    return f"{count} {one if count == 1 else many}"


def user_ref(user):
    """``UserRef`` of the contract: id and display name (never the email)."""
    if user is None:
        return None
    name = user.get_full_name().strip() or (user.username or '').split('@')[0] or "Usuario"
    return {'id': str(user.pk), 'name': name}


def _amount(value):
    return format(Decimal(value), 'f')


def _sort_key(item):
    return item['created_at'], _ORDER.get(item['type'], 99)


def _newest_first(items):
    return sorted(items, key=_sort_key, reverse=True)


class _Feed:
    def __init__(self, project):
        self.project = project
        self.items = []
        # Transaction id -> its items: one movement of the balance, never split by the cut.
        self.movements = {}

    def add(self, kind, at, description, *, source='', actor=None, amount=None, platform=None,
            reservation_state=None, movement=None):
        if at is None:
            return
        item = {
            'id': str(uuid.uuid5(_NAMESPACE, f"{self.project.pk}:{kind}:{source}")),
            'type': kind,
            'actor': user_ref(actor),
            'created_at': at,
            'description': description,
            'amount': _amount(amount) if amount is not None else None,
        }
        if platform is not None:
            item['platform'] = platform
        if reservation_state is not None:
            item['reservation_state'] = reservation_state
        self.items.append(item)
        if movement is not None:
            self.movements.setdefault(movement, []).append(item)

    def sorted(self):
        """
        At most MAX_ITEMS, newest first. The movements of the balance go in
        first, whole, the newest first, in all the room but EVENT_ROOM; the
        other items fill what is left, the newest first.
        """
        money = {id(item) for items in self.movements.values() for item in items}
        others = _newest_first(item for item in self.items if id(item) not in money)
        room = MAX_ITEMS - min(len(others), EVENT_ROOM)
        kept = []
        for group in sorted(self.movements.values(), key=lambda items: max(map(_sort_key, items)), reverse=True):
            if len(kept) + len(group) > room:
                break
            kept.extend(group)
        kept.extend(others[:MAX_ITEMS - len(kept)])
        return _newest_first(kept)


def _uuid(value):
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _linked_reservations(metadata):
    """{metadata key: transaction id} of the reservations the project's metadata holds in a key."""
    linked = {}
    for key, value in metadata.items():
        txn_id = _uuid(value) if key.endswith('reservation_id') else None
        if txn_id is not None:
            linked[key] = txn_id
    return linked


def _replaced_reservations(metadata):
    """The transaction ids a later reservation replaced in their key."""
    replaced = metadata.get(REPLACED_KEY)
    if not isinstance(replaced, list):
        return set()
    return {txn_id for txn_id in map(_uuid, replaced) if txn_id is not None}


def _project_reservations(project, named):
    """
    The reservations of ``project``, oldest first, in one query: the ones
    linked to it and, without a project, the ones its metadata ``named``. Only
    from its workspace's wallet: another project's or workspace's never.
    """
    return list(
        Transaction.objects.filter(
            Q(project_id=project.pk) | Q(project__isnull=True, pk__in=named),
            wallet__workspace_id=project.workspace_id,
            transaction_type=Transaction.Type.SPEND,
            status__in=_MOVED,
        ).select_related('created_by').order_by('created_at', 'pk')
    )


def _purpose(txn, key):
    description = txn.description or ''
    for prefix, purpose in _BY_DESCRIPTION:
        if description.startswith(prefix):
            return purpose
    for prefix, what in _CLIP_DESCRIPTIONS:
        if description.startswith(prefix) and description[len(prefix):].strip():
            what = what.format(description[len(prefix):].strip())
            return _Purpose(f"Reserva por {what}", f"Cobro por {what}", True)
    if key is not None:
        return _BY_KEY.get(key, _GENERIC)
    return _BY_CATEGORY.get(txn.category, _GENERIC)


def _reservation_state(txn, reserved):
    """How a reservation ended: what the web app shows next to it instead of a second charge."""
    if txn.status == Transaction.Status.COMPLETED:
        return 'partially_charged' if reserved > txn.amount else 'charged'
    if txn.status == Transaction.Status.FAILED:
        return 'refunded'
    return 'reserved'


def _add_movement(feed, txn, purpose):
    """The items of one reservation: its reservation and, once settled, its charge and what came back."""
    reserved = _reserved(txn)
    settled = txn.settled_at or txn.created_at
    state = _reservation_state(txn, reserved)
    source = str(txn.pk)
    feed.add(
        'tokens_reserved', txn.created_at, purpose.reserved, source=source, actor=txn.created_by,
        amount=-reserved, reservation_state=state, movement=txn.pk,
    )
    if txn.status == Transaction.Status.COMPLETED:
        feed.add(
            'tokens_charged', settled, purpose.charged, source=source, amount=-txn.amount,
            reservation_state=state, movement=txn.pk,
        )
        if reserved > txn.amount:
            returned_text = (
                "Devolución por los clips que no se generaron" if purpose.render
                else "Devolución de la parte que no se usó"
            )
            feed.add(
                'tokens_refunded', settled, returned_text, source=source, amount=reserved - txn.amount,
                reservation_state=state, movement=txn.pk,
            )
    elif txn.status == Transaction.Status.FAILED:
        feed.add(
            'tokens_refunded', settled, "Devolución de la reserva", source=source, amount=reserved,
            reservation_state=state, movement=txn.pk,
        )


def _tokens(amount):
    """ "12,50 tokens", "1.250 tokens", "1 token": as the bell writes them. """
    return f"{format_tokens(amount)} {'token' if Decimal(amount) == 1 else 'tokens'}"


def _reserved(txn):
    return txn.reserved_amount if txn.reserved_amount is not None else txn.amount


# The clips each render was for and how they ended (tasks/ingestion.py writes it at the close).
RENDER_OUTCOMES_KEY = 'render_outcomes'


_NO_OUTCOME = {'scope': None, 'clips': 0, 'ready': 0, 'failed': 0, 'kept': 0, 'stopped': 0}
# The renders someone stopped (tasks/ingestion.py RENDER_STOPS_KEY): who stopped each.
RENDER_STOPS_KEY = 'render_stops'


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _render_outcomes(metadata):
    """{reservation id: its entry of RENDER_OUTCOMES_KEY}, with every count a number."""
    entries = metadata.get(RENDER_OUTCOMES_KEY)
    outcomes = {}
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get('reservation'), str):
            outcomes[entry['reservation']] = {
                'scope': entry.get('scope'),
                **{name: _count(entry.get(name)) for name in ('clips', 'ready', 'failed', 'kept', 'stopped')},
            }
    return outcomes


def _stoppers(metadata):
    """{reservation id: the user who stopped the render it paid} (one query, only when a render was stopped)."""
    from django.contrib.auth import get_user_model

    stops = metadata.get(RENDER_STOPS_KEY)
    by = {
        entry['reservation']: str(entry['by'])
        for entry in (stops if isinstance(stops, list) else [])
        if isinstance(entry, dict) and isinstance(entry.get('reservation'), str) and entry.get('by')
    }
    if not by:
        return {}
    wanted = {user_id for user_id in by.values() if _uuid(user_id) is not None}
    users = {str(user.pk): user for user in get_user_model().objects.filter(pk__in=wanted)} if wanted else {}
    return {reservation: users[user_id] for reservation, user_id in by.items() if user_id in users}


def _clip_title(txn):
    """The title a reservation of one clip was written with (its render, its retry), or None."""
    description = txn.description or ''
    for prefix, _what in _CLIP_DESCRIPTIONS:
        if description.startswith(prefix) and description[len(prefix):].strip():
            return description[len(prefix):].strip()
    return None


def _refunded_text(txn, kept, paid, whole_video, clip_failed=False):
    """
    What ``render_finished`` says of a render returned whole (``txn``,
    FAILED): it delivered nothing. ``kept`` of the ``paid`` clips it was for
    are delivered all the same: the ones the user had before it, given back as
    they were. All of them: "the clip(s) before stayed". Only some (a rerender
    of a partial project: the others were failed before it and still are):
    "the ones you had stayed". A retry is of a failed clip, and so is the
    render of one clip that ended failed (``clip_failed``): there was nothing
    to keep.
    """
    refund = f"Te devolvimos {_tokens(_reserved(txn))}."
    if kept and kept == paid:
        if whole_video:
            what = "quedó el video anterior"
        else:
            what = "quedó el clip anterior" if kept == 1 else "quedaron los clips anteriores"
        return f"No se pudo volver a renderizar: {what}. {refund}"
    if kept:
        what = "quedó el clip que ya tenías" if kept == 1 else "quedaron los clips que ya tenías"
        return f"No se pudo volver a renderizar: {what}. {refund}"
    if (txn.description or '').startswith(_RETRY_PREFIX) or (clip_failed and not whole_video):
        return f"No se pudo renderizar el clip: sigue con error. {refund}"
    if whole_video:
        return f"El render del video falló. {refund}"
    return f"No se pudo renderizar: no se generó ningún clip. {refund}"


def _refunded_render_text(txn, key, metadata, clips, whole_video):
    """
    ``_refunded_text`` of a render whose outcome was not kept (it closed
    before RENDER_OUTCOMES_KEY), read from what the project has now: only the
    last render asked for later says which clips it was for
    (``clip_render_clip_ids``), and the ones delivered are the ones it kept.
    """
    paid = metadata.get('clip_render_clip_ids') if key == 'clip_render_reservation_id' else None
    paid = [clips.get(_uuid(clip_id)) for clip_id in paid] if isinstance(paid, list) else []
    kept = sum(1 for status in paid if status in ('completed', 'published'))
    return _refunded_text(txn, kept, len(paid), whole_video)


def stopped_render_text(txn, outcome, whole_video):
    """
    What ``render_finished`` says of a render someone stopped (``outcome``
    counts the clips the stop took out of the queue): how many were left
    without rendering, what the clips that were already rendering gave, and
    what came back (the whole reservation when nothing was delivered; the
    share of what was not, otherwise). Never that it failed or simply ended.
    The bell says the same words (notifications.render_stopped_message).
    """
    reserved = _reserved(txn)
    returned = reserved if txn.status == Transaction.Status.FAILED else reserved - txn.amount
    refund = f" Te devolvimos {_tokens(returned)}." if returned > 0 else ""
    if whole_video:
        # Only a render asked for later is stopped: the video it had, if any, stays.
        what = "quedó el video anterior" if outcome['kept'] else "el video quedó sin renderizar"
        return f"Render detenido: {what}.{refund}"
    fresh = max(0, outcome['ready'] - outcome['kept'])
    parts = [_plural(outcome['stopped'], 'clip sin renderizar', 'clips sin renderizar')]
    if fresh:
        parts.append(_plural(fresh, 'clip listo', 'clips listos'))
    if outcome['failed']:
        parts.append(f"{outcome['failed']} con error")
    counted = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} y {parts[-1]}"
    return f"Render detenido: {counted}.{refund}"


def _outcome_refunded_text(txn, outcome, whole_video):
    if outcome.get('stopped'):
        return stopped_render_text(txn, outcome, whole_video)
    return _refunded_text(
        txn, outcome['kept'], outcome['clips'], whole_video,
        clip_failed=outcome['scope'] == 'clip' and outcome['failed'] > 0,
    )


def refunded_render_text(project, txn):
    """
    The ``description`` of the ``render_finished`` of a render returned whole
    (``txn``, a reservation of ``project``). For the bell of one clip's render
    (notifications.clip_render_failed_message): the same words as the feed.
    """
    metadata = project.metadata if isinstance(project.metadata, dict) else {}
    whole_video = _is_whole_video(project, metadata)
    outcome = _render_outcomes(metadata).get(str(txn.pk))
    if outcome is not None:
        return _outcome_refunded_text(txn, outcome, whole_video)
    key = next((key for key, txn_id in _linked_reservations(metadata).items() if txn_id == txn.pk), None)
    clips = dict(VideoClip.objects.filter(project_id=project.pk).values_list('pk', 'status'))
    return _refunded_render_text(txn, key, metadata, clips, whole_video)


def _kept_text(txn):
    """Charged in part and nothing failed: the bell's words (notifications.render_finished_message)."""
    return (
        "No pudimos volver a generar todos los clips: los que ya tenías quedaron como estaban. "
        f"Te devolvimos {_tokens(_reserved(txn) - txn.amount)}."
    )


def _counted_text(ready, failed):
    if failed:
        return f"Terminó el render: {_plural(ready, 'clip listo', 'clips listos')} y {failed} con error"
    return f"Terminó el render: {_plural(ready, 'clip listo', 'clips listos')}"


def _finished_text(txn, outcome, whole_video):
    """
    What ``render_finished`` says of the render ``txn`` paid, settled, from
    its ``outcome`` (None: it closed before the outcomes were kept, and it
    was charged: only that it ended).
    """
    if txn.status == Transaction.Status.FAILED:
        return _outcome_refunded_text(txn, outcome or _NO_OUTCOME, whole_video)
    if outcome is not None and outcome['stopped']:
        return stopped_render_text(txn, outcome, whole_video)
    if whole_video:
        return "Terminó el render del video"
    title = _clip_title(txn)
    if title is not None:
        return f"Terminó el render de «{title}»"
    partial = _reserved(txn) > txn.amount
    if outcome is None:
        return "Terminó el render: parte falló" if partial else "Terminó el render"
    if partial and outcome['kept'] and not outcome['failed']:
        return _kept_text(txn)
    return _counted_text(outcome['ready'], outcome['failed'])


def _last_render_text(project, paying, key, metadata, clips, whole_video):
    """
    What ``render_finished`` says of the last render (``paying``) of a project
    that ended ``completed`` or ``partial``, when its outcome was not kept:
    the clips it counts are the ones the project has now.
    """
    statuses = [status for _pk, status, _created in clips]
    ready = sum(1 for status in statuses if status in ('completed', 'published'))
    failed = sum(1 for status in statuses if status == 'failed')
    if paying.status == Transaction.Status.FAILED:
        # Returned whole: that render delivered nothing, whatever the project has from before.
        return _refunded_render_text(
            paying, key, metadata, {pk: status for pk, status, _created in clips}, whole_video,
        )
    if whole_video:
        return "Terminó el render del video" if not failed else "El render del video falló"
    if paying.status == Transaction.Status.COMPLETED and _clip_title(paying) is not None:
        return f"Terminó el render de «{_clip_title(paying)}»"
    if project.status == VideoProject.Status.COMPLETED and _reserved(paying) > paying.amount:
        # Charged in part and nothing is failed: the clips it could not generate got back the file they had.
        return _kept_text(paying)
    return _counted_text(ready, failed)


def _prompt_description(pte):
    status = pte.get('status') if isinstance(pte, dict) else None
    if status == 'applied':
        return "La IA aplicó la configuración del prompt"
    if status == 'empty':
        return "La IA no encontró nada para cambiar en el prompt"
    return "No pudimos aplicar el prompt: el proyecto siguió con su configuración"


def _is_whole_video(project, metadata):
    return project.project_type == VideoProject.Type.SINGLE_EDIT and metadata.get('priced_duration_s') is not None


def build_activity(project):
    """The activity items of ``project`` (contract ``ActivityItem[]``), newest first."""
    metadata = project.metadata if isinstance(project.metadata, dict) else {}
    feed = _Feed(project)
    feed.add('project_created', project.created_at, "Creó el proyecto", actor=project.uploaded_by)

    linked = _linked_reservations(metadata)
    keys = {txn_id: key for key, txn_id in linked.items()}
    transactions = _project_reservations(project, _replaced_reservations(metadata) | set(keys))
    by_id = {txn.pk: txn for txn in transactions}
    usage = dict(
        AIUsageRecord.objects.filter(
            project_id=project.pk, success=True,
            stage__in=[AIUsageRecord.Stage.PROMPT_PARSE, AIUsageRecord.Stage.SELECTION],
        ).values_list('stage').annotate(last=Max('created_at'))
    )
    clips = list(VideoClip.objects.filter(project_id=project.pk).values_list('pk', 'status', 'created_at'))
    clip_statuses = [(status, created) for _pk, status, created in clips]

    # Prompt-to-Edit: parsed at the start of the ingestion.
    if metadata.get('pte'):
        feed.add(
            'prompt_applied', usage.get(AIUsageRecord.Stage.PROMPT_PARSE) or project.created_at,
            _prompt_description(metadata['pte']),
        )

    approval = by_id.get(linked.get('render_reservation_id'))
    whole_video = _is_whole_video(project, metadata)
    if not whole_video and (project.status == VideoProject.Status.AWAITING_APPROVAL or approval is not None):
        suggested = (project.ai_rationale_log or {}).get('suggestions_count')
        if isinstance(suggested, bool) or not isinstance(suggested, int) or suggested < 0:
            # Not recorded: the clips there are now (fewer than suggested once a
            # review left some out, which deletes them).
            suggested = len(clip_statuses)
        first_clip = min((created for _status, created in clip_statuses), default=None)
        feed.add(
            'review_ready', usage.get(AIUsageRecord.Stage.SELECTION) or first_clip,
            f"Listo para revisar: {_plural(suggested, 'clip sugerido', 'clips sugeridos')}",
        )
    if approval is not None:
        approved = metadata.get('render_clip_ids')
        count = len(approved) if isinstance(approved, list) else len(project.approved_segments or [])
        feed.add(
            'review_approved', approval.created_at,
            f"Aprobó {_plural(count, 'clip', 'clips')} para renderizar",
            source=str(approval.pk), actor=approval.created_by,
        )

    renders = []  # the reservations that paid a render
    processed = False
    for txn in transactions:
        purpose = _purpose(txn, keys.get(txn.pk))
        if purpose in _PROCESSING:
            # Oldest first: the first one is the creation, a later one a re-dispatch.
            purpose = _REDISPATCH if processed else _CREATION
            processed = True
        if purpose.render or (whole_video and purpose in _PROCESSING):
            renders.append(txn)
        _add_movement(feed, txn, purpose)

    # One per render that closed. What it says is read from how it ended
    # (RENDER_OUTCOMES_KEY); the last render of a project that ended, when it
    # closed before the outcomes were kept, from the clips the project has now.
    outcomes = _render_outcomes(metadata)
    stoppers = _stoppers(metadata)
    ended = project.status in (VideoProject.Status.COMPLETED, VideoProject.Status.PARTIAL)
    last = max(renders, key=lambda txn: txn.settled_at or txn.created_at, default=None)
    for txn in renders:
        outcome = outcomes.get(str(txn.pk))
        if outcome is None and txn is last and ended:
            text = _last_render_text(project, txn, keys.get(txn.pk), metadata, clips, whole_video)
        elif txn.status == Transaction.Status.RESERVED:
            continue  # still rendering, or its settle is still to run
        elif outcome is None and txn.status == Transaction.Status.FAILED:
            # Returned and nothing says why: a project that failed before the render, most times.
            continue
        else:
            text = _finished_text(txn, outcome, whole_video)
        feed.add(
            'render_finished', txn.settled_at or txn.created_at, text, source=str(txn.pk),
            actor=stoppers.get(str(txn.pk)) if outcome is not None and outcome['stopped'] else None,
        )

    if project.status == VideoProject.Status.FAILED:
        feed.add('project_failed', project.pipeline_error_at or project.created_at, "El proceso falló")

    posts = (
        ScheduledPost.objects.filter(video_clip__project_id=project.pk)
        .exclude(status=ScheduledPost.Status.DRAFT)
        .select_related('video_clip')
        .order_by('-created_at')[:MAX_ITEMS]
    )
    for post in posts:
        clip_title = post.video_clip.title
        network = PLATFORM_NAMES.get(post.platform, post.platform)
        source = str(post.pk)
        feed.add(
            'post_scheduled', post.created_at, f"Se programó «{clip_title}» en {network}",
            source=source, platform=post.platform,
        )
        if post.status == ScheduledPost.Status.PUBLISHED:
            feed.add('post_published', post.updated_at, f"Se publicó «{clip_title}» en {network}", source=source, platform=post.platform)
        elif post.status == ScheduledPost.Status.FAILED:
            feed.add(
                'post_failed', post.updated_at, f"Falló la publicación de «{clip_title}» en {network}",
                source=source, platform=post.platform,
            )

    return feed.sorted()
