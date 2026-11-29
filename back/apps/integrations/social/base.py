"""
What every social publishing provider offers, in our terms: our networks
(the values of ScheduledPost.Platform), our TikTok options (the contract's
TikTokOptions) and our error codes (errors.py). Each provider translates them
to its own API, so the rest of the backend never sees Ayrshare's (or a later
provider's) names, ids or messages.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from .errors import PermanentError, TIKTOK_OPTIONS_MISSING

# Our networks: ScheduledPost.Platform and the contract's Platform.
TIKTOK = 'TIKTOK'
INSTAGRAM_REELS = 'INSTAGRAM_REELS'
YOUTUBE_SHORTS = 'YOUTUBE_SHORTS'
PLATFORMS = (TIKTOK, INSTAGRAM_REELS, YOUTUBE_SHORTS)

# (connect, read) seconds of a publish request. The provider fetches the video
# from our URL inside the request, so the read limit is generous; without one a
# stalled connection held the worker forever. Nothing reached the provider
# when the connect limit passes (retried); after the read limit the post may
# be out (OutcomeUnknownError, never retried).
PUBLISH_TIMEOUT_SECONDS = (10, 300)
# How long a publish attempt may hold its post: the slowest answer plus the
# rest of the task. tasks.social's lock lives this long, and the API and the
# workspace delete count a PROCESSING post as live for this long
# (views_workspaces.POST_PROCESSING_WINDOW, services/scheduled_posts.POST_STUCK_AFTER).
PUBLISH_LOCK_TTL_SECONDS = PUBLISH_TIMEOUT_SECONDS[1] + 300
# Every other call (profiles, links, accounts) waits for no video.
ADMIN_TIMEOUT_SECONDS = (10, 30)
# Reading the accounts serves a screen: a slow provider must not hold a web worker for long.
ACCOUNTS_TIMEOUT_SECONDS = (3, 8)
# Asking for the link of a post that is already out (post_link): a periodic sweep, never a person waiting.
LINK_TIMEOUT_SECONDS = (3, 10)

# TikTok's privacy levels, as the contract and the posts store them.
TIKTOK_PRIVACY_LEVELS = ('PUBLIC_TO_EVERYONE', 'MUTUAL_FOLLOW_FRIENDS', 'FOLLOWER_OF_CREATOR', 'SELF_ONLY')
TIKTOK_FLAGS = ('allow_comment', 'allow_duet', 'allow_stitch', 'brand_organic', 'branded_content')


class AccountStatus:
    CONNECTED = 'connected'
    # Connected, but the network asks to authorize it again before it publishes.
    EXPIRED = 'expired'
    DISCONNECTED = 'disconnected'


@dataclass(frozen=True)
class Account:
    """
    One network of a profile. ``username`` as the network shows it ("@estudionorte"), when known.
    ``tiktok``: for a connected TikTok account, what TikTok lets it publish with, when the provider
    says (TikTok's creator info): {privacy_options: [our privacy levels], comment_disabled,
    duet_disabled, stitch_disabled}. None when the provider does not tell (Ayrshare).
    """

    platform: str
    status: str
    username: Optional[str] = None
    connected_at: Optional[datetime] = None
    tiktok: Optional[dict] = None


@dataclass(frozen=True)
class CreatedProfile:
    """A profile the provider just created: ``ref`` for SocialProfile.provider_ref (may be a secret), ``provider_id`` safe to log."""

    ref: str
    provider_id: str = ''


@dataclass(frozen=True)
class TikTokOptions:
    """What TikTok audits for a direct post (map E1.4). The flags left out are False (they start unchecked)."""

    privacy_level: str
    allow_comment: bool = False
    allow_duet: bool = False
    allow_stitch: bool = False
    brand_organic: bool = False
    branded_content: bool = False

    @classmethod
    def from_post(cls, value):
        """The options a post stores (serializers_social.clean_tiktok); without a privacy level, PermanentError."""
        if not isinstance(value, dict) or value.get('privacy_level') not in TIKTOK_PRIVACY_LEVELS:
            raise PermanentError(TIKTOK_OPTIONS_MISSING)
        return cls(value['privacy_level'], **{flag: value.get(flag) is True for flag in TIKTOK_FLAGS})


def allowed_tiktok_privacy_levels():
    """
    The TikTok privacy levels this environment lets a post go out with, in the contract's order:
    all of them, or the ones of SOCIAL_TIKTOK_PRIVACY_LEVELS (a demo that publishes for real allows
    only SELF_ONLY). The one rule of what the API offers, what it accepts and what the publisher sends.
    """
    from django.conf import settings

    chosen = set(getattr(settings, 'SOCIAL_TIKTOK_PRIVACY_LEVELS', None) or ())
    if not chosen:
        return TIKTOK_PRIVACY_LEVELS
    return tuple(level for level in TIKTOK_PRIVACY_LEVELS if level in chosen)


@dataclass(frozen=True)
class PublishRequest:
    """
    One post on one network. ``text`` is what goes out (caption and hashtags;
    empty is allowed). ``title`` is the video's title where the network needs
    one (YouTube). ``tiktok`` is required for TikTok. ``idempotency_key`` is the
    same for every attempt the provider could have received (idempotency_key()).
    """

    platform: str
    media_url: str
    text: str
    title: str
    idempotency_key: str
    tiktok: Optional[TikTokOptions] = None


@dataclass(frozen=True)
class PublishResult:
    """
    ``external_id``: the post's id at the provider. ``post_url``: its public
    link, when the network gave one. ``pending``: the network accepted it and
    still processes it (TikTok answers so until it finishes, usually 1 or 2
    minutes): the post is out of our hands, with no link yet. A provider
    answers a PublishResult only once the network's own result says the post
    went out; an upload the provider still has in its queue is never one.
    """

    external_id: Optional[str]
    post_url: Optional[str]
    pending: bool = False


@dataclass(frozen=True)
class PostLink:
    """
    What the provider says later about a post it already took (SocialProvider.post_link).
    ``post_url``: the network's link, once it has one. ``failed``: the network could not process
    the video after accepting it (TikTok); it may still change its mind, so nobody acts on it alone.
    """

    post_url: Optional[str] = None
    failed: bool = False


def idempotency_key(post_id, version):
    """
    The key the provider uses to refuse a repeated publish. One per post and
    key version: the worker's retries send the same one, so an attempt that
    reached the provider is never published twice; ScheduledPost.publish_key_version
    moves when the user retries (the provider refuses a used key forever, even
    after a failure) or when the provider said for certain that nothing went out.
    """
    return f"onecreator-post-{post_id}-v{version}"


class SocialProvider(ABC):
    """
    One publishing service. ``profile`` is the workspace's SocialProfile: each
    method reads its ``provider_ref`` and never stores it anywhere else. Every
    method raises the errors of errors.py and nothing else; none of them logs
    a provider message, a profile key or the user's text.
    """

    #: SocialProfile.provider of the profiles it holds.
    name = ''
    #: For people (logs, admin, the task's result).
    display_name = ''

    @abstractmethod
    def create_profile(self, workspace):
        """A new, empty profile for the workspace: CreatedProfile. Lazily, the first time it connects a network."""

    @abstractmethod
    def connect_url(self, profile, platform, return_url=None):
        """A URL that opens the provider's page to authorize ``platform`` in the profile; ``return_url`` after it."""

    @abstractmethod
    def accounts(self, profile):
        """An Account for each of our networks (PLATFORMS), in that order."""

    @abstractmethod
    def disconnect(self, profile, platform):
        """Unlinks ``platform`` from the profile. Not linked is not an error."""

    @abstractmethod
    def delete_profile(self, profile):
        """Deletes the profile at the provider for good. Already gone is not an error."""

    @abstractmethod
    def publish(self, profile, request):
        """
        Publishes ``request`` (PublishRequest) and answers PublishResult. However many calls it
        makes to learn the result, it waits no longer than one call with PUBLISH_TIMEOUT_SECONDS
        would: PUBLISH_LOCK_TTL_SECONDS is sized for that.
        """

    def post_link(self, profile, platform, external_id):
        """
        The link of a post this provider already published without one (PublishResult.pending:
        TikTok processes the video after accepting it): PostLink, with no ``post_url`` while the
        network has none. One read-only call, LINK_TIMEOUT_SECONDS at most; it never publishes
        anything. None: this provider cannot tell later.
        """
        return None
