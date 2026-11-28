"""Temporary render URLs for intermediaries, which fetch the media themselves."""
import logging
import shutil
import time
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from apps.integrations.social.errors import RetryableError

from .publishing import prepare_media
from .storage_service import _get_r2_client, provider_media_url

logger = logging.getLogger(__name__)
PREFIX = 'exports/social/'
URL_SECONDS = 3600
# Allow a provider to fetch after an uncertain response. Never delete an
# object while a URL signed for it is still valid.
RETENTION_SECONDS = 2 * URL_SECONDS


def _client():
    from botocore.config import Config

    return _get_r2_client(Config(connect_timeout=5, read_timeout=20, retries={'total_max_attempts': 1}))


def trimmed_media_url(clip_key, platform, trim_at, limit):
    from botocore.exceptions import BotoCoreError, ClientError

    now = timezone.now()
    key = f'{PREFIX}{now:%Y%m%d%H}-{uuid.uuid4().hex}.mp4'
    with prepare_media(clip_key, platform, time.monotonic() + 180, trim_at=trim_at, duration_limit=limit) as media:
        try:
            if settings.USE_R2:
                with _client() as client, media.path.open('rb') as stream:
                    client.put_object(
                        Bucket=settings.CLOUDFLARE_R2_BUCKET_NAME, Key=key, Body=stream, ContentType='video/mp4',
                    )
            else:
                target = Path(settings.MEDIA_ROOT) / key
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(media.path, target)
                key = str(target)
            return provider_media_url(key, expiration_seconds=URL_SECONDS)
        except (OSError, BotoCoreError, ClientError):
            raise RetryableError(detail='temporary media storage unavailable') from None


def cleanup_expired_publish_variants():
    from botocore.exceptions import BotoCoreError, ClientError

    cutoff = timezone.now() - timedelta(seconds=RETENTION_SECONDS)
    try:
        if settings.USE_R2:
            bucket = settings.CLOUDFLARE_R2_BUCKET_NAME
            with _client() as client:
                listing = client.list_objects_v2(Bucket=bucket, Prefix=PREFIX, MaxKeys=500)
                expired = [
                    {'Key': item['Key']} for item in listing.get('Contents', []) if item['LastModified'] < cutoff
                ]
                if expired:
                    client.delete_objects(Bucket=bucket, Delete={'Objects': expired, 'Quiet': True})
        else:
            for path in (Path(settings.MEDIA_ROOT) / PREFIX).glob('*.mp4'):
                try:
                    if path.stat().st_mtime < cutoff.timestamp():
                        path.unlink(missing_ok=True)
                except FileNotFoundError:
                    continue
    except (OSError, BotoCoreError, ClientError) as exc:
        logger.warning('publish.variant_cleanup_failed error=%s', type(exc).__name__)
