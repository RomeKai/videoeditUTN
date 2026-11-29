import logging
import os
import shutil
import uuid
from urllib.parse import urlsplit
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings

logger = logging.getLogger(__name__)


def _is_local() -> bool:
    """Returns True when USE_R2=False — all operations work on the local filesystem."""
    return not getattr(settings, 'USE_R2', False)


def delete_upload(name, project_id=None) -> None:
    """
    Deletes the upload (``source_file``) of a project that was never created.
    The request saves it through Django's storage, under ``MEDIA_ROOT``, with
    USE_R2 too: only the ingestion copies it to R2, so there is no R2 object
    yet. Best effort, like ``delete_preview_files``: a file that cannot be
    deleted is logged and left.
    """
    if not name:
        return
    from apps.videos.models import VideoProject

    storage = VideoProject._meta.get_field('source_file').storage
    try:
        storage.delete(name)
    except Exception as exc:
        logger.warning("upload.cleanup_failed project_id=%s error=%s", project_id, type(exc).__name__)
        return
    logger.info("upload.deleted project_id=%s", project_id)


def _local_media_file(path):
    """
    ``path`` if it is a regular file under ``MEDIA_ROOT``, else None: never a
    relative path, a link, a directory, nor anything that resolves outside it.
    """
    if not path or not os.path.isabs(path) or os.path.islink(path) or not os.path.isfile(path):
        return None
    root = os.path.realpath(str(settings.MEDIA_ROOT))
    real = os.path.realpath(path)
    try:
        inside = os.path.commonpath([root, real]) == root and real != root
    except ValueError:
        return None
    return real if inside else None


def _local_file_in_use(real) -> bool:
    """
    True when a row still points at the local file ``real`` (a realpath): the
    video or the proxy of a project, or the file of a clip. The keys are
    compared as paths, so another spelling of the same file counts
    (``raw/../raw/v.mp4``).
    """
    from apps.videos.models import VideoClip, VideoProject

    name = os.path.basename(real)
    keys = set()
    for column in ('original_r2_key', 'proxy_r2_key'):
        keys.update(VideoProject.objects.filter(**{f'{column}__endswith': name}).values_list(column, flat=True))
    keys.update(VideoClip.objects.filter(s3_object_key__endswith=name).values_list('s3_object_key', flat=True))
    return any(os.path.isabs(key) and os.path.realpath(key) == real for key in keys)


def delete_project_local_files_on_commit(project) -> None:
    """
    With local files (USE_R2=False), deletes the video of a deleted project
    and its proxy once the delete commits: ``source_file``, ``original_r2_key``
    and ``proxy_r2_key``, which are then paths under ``MEDIA_ROOT``. Nothing
    else deleted them, and a source weighs up to MAX_UPLOAD_BYTES.

    Only that project's files: a path outside ``MEDIA_ROOT`` (or a link, or a
    relative key) is left, and so is a file another project or a clip still
    uses (_local_file_in_use; the rows are read after the commit). Best effort: a file that cannot be
    deleted is logged and left; it never fails the delete. With R2 nothing
    changes: this does nothing.
    """
    if not _is_local():
        return
    from django.db import transaction
    from django.db.models import Q

    from apps.videos.models import VideoProject

    project_id = project.pk
    source_name = project.source_file.name if project.source_file else ''
    paths = {}  # the path as the rows have it -> the column filters that would still use it
    if source_name:
        try:
            paths[project.source_file.path] = Q(source_file=source_name)
        except Exception:  # SuspiciousFileOperation: a name that leaves MEDIA_ROOT
            pass
    for key in (project.original_r2_key, project.proxy_r2_key):
        if key:
            paths.setdefault(key, Q(pk__in=()))
    if not paths:
        return

    def _delete():
        deleted = 0
        for path, by_name in paths.items():
            try:
                real = _local_media_file(path)
                if real is None:
                    continue
                if VideoProject.objects.filter(by_name).exists() or _local_file_in_use(real):
                    continue
                os.remove(real)
                deleted += 1
            except Exception as exc:
                logger.warning("project.file_cleanup_failed project_id=%s error=%s", project_id, type(exc).__name__)
        logger.info("project.files_deleted project_id=%s files=%d", project_id, deleted)

    transaction.on_commit(_delete)


# Deletes are small requests that some callers make while holding a row lock
# (the preview cleanup): a hung connection must give up in seconds, not after
# boto's defaults. Uploads and downloads of whole videos keep the defaults.
DELETE_CLIENT_CONFIG = Config(connect_timeout=5, read_timeout=15, retries={'max_attempts': 2, 'mode': 'standard'})


def _get_r2_client(config=None):
    """Creates and returns a boto3 S3 client configured for Cloudflare R2."""
    return boto3.client(
        's3',
        endpoint_url=settings.CLOUDFLARE_R2_ENDPOINT_URL,
        aws_access_key_id=settings.CLOUDFLARE_R2_ACCESS_KEY_ID,
        aws_secret_access_key=settings.CLOUDFLARE_R2_SECRET_ACCESS_KEY,
        region_name=settings.CLOUDFLARE_R2_REGION,
        config=config,
    )


def absolute_media_url(path: str, request=None) -> str:
    """
    A local /media/ path as a URL the browser can open from another origin.
    The web app is not served by Django, so a relative path would be asked to
    the web app's origin, which has no such file.

    With the request, the origin is the one the client used (its ``Host``,
    also behind a proxy that forwards it). Without one (a Celery task),
    ``MEDIA_PUBLIC_BASE_URL`` if it is set. Otherwise the path stays relative.
    A URL that already has a scheme is returned as it is.
    """
    if '://' in path:
        return path
    if request is not None:
        return request.build_absolute_uri(path)
    base = (getattr(settings, 'MEDIA_PUBLIC_BASE_URL', '') or '').rstrip('/')
    return f"{base}/{path.lstrip('/')}" if base else path


def provider_media_url(object_key: str, expiration_seconds: int = 3600) -> str:
    """
    The URL a publishing provider downloads a clip from (upload_to_social_network).
    With R2, the presigned GET, as always. With local files (USE_R2=False) the
    worker has no request to take the origin from, and the provider cannot open
    a relative /media/ path: the origin is MEDIA_PUBLIC_BASE_URL, or else
    FRONTEND_URL, where the demo's proxy serves /media/ next to the web app.
    Only a local or dev test of a provider gets here (a double of Ayrshare).
    """
    url = CloudflareR2Manager.generate_presigned_url(object_key, expiration_seconds=expiration_seconds)
    if '://' in url:
        return url
    # Its origin, never its path: a web app served under a path still has /media/ at the root.
    web = urlsplit(getattr(settings, 'FRONTEND_URL', '') or '')
    if web.scheme not in ('http', 'https') or not web.netloc:
        return url
    return f"{web.scheme}://{web.netloc}/{url.lstrip('/')}"


class StoredFileCopyError(Exception):
    """A stored file could not be copied (missing source, storage down)."""


def copy_stored_file(storage, source_name: str, dest_name: str) -> None:
    """
    Copies a file kept by a Django storage (a ``FileField``) to another name
    in the same storage, without passing through the request: the two rows
    then own separate objects.

    A ``FileSystemStorage`` (what the model file fields use today, with
    USE_R2 too) copies the file under ``MEDIA_ROOT``. Any other storage is a
    bucket: the copy is a server-side ``CopyObject``, so the bytes never come
    to this process. Raises ``StoredFileCopyError``; a partial local copy is
    removed.

    The destination must be another name. A storage that hands back the same
    name (one that overwrites, like ``S3Boto3Storage`` with
    ``file_overwrite=True``) would leave both rows on one object, so it is an
    error and nothing is copied.
    """
    from django.core.files.storage import FileSystemStorage

    if dest_name == source_name:
        raise StoredFileCopyError("SameName")

    if isinstance(storage, FileSystemStorage):
        source, dest = storage.path(source_name), storage.path(dest_name)
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(source, dest)
        except OSError as exc:
            try:
                os.remove(dest)
            except OSError:
                pass
            raise StoredFileCopyError(type(exc).__name__) from exc
        return

    bucket = getattr(storage, 'bucket_name', None) or settings.CLOUDFLARE_R2_BUCKET_NAME
    location = (getattr(storage, 'location', '') or '').strip('/')
    source_key, dest_key = (f"{location}/{name}" if location else name for name in (source_name, dest_name))
    try:
        CloudflareR2Manager.copy_object(source_key, dest_key, bucket=bucket)
    except Exception as exc:  # botocore: ClientError, timeouts, connection errors
        raise StoredFileCopyError(type(exc).__name__) from exc


class CloudflareR2Manager:
    """
    Static manager for all Cloudflare R2 operations.
    Uses the CLOUDFLARE_R2_* settings defined in base.py.
    """

    @staticmethod
    def get_client():
        return _get_r2_client()

    @staticmethod
    def upload_video(local_path: str = None, user_id: str = "system", folder: str = "", **kwargs) -> str:
        """
        Uploads a file to R2 and returns its object key.
        Key format: videos/{user_id}/{folder}/{uuid}.ext

        When USE_R2=False, skips R2 and returns the local path as the key.
        Supports both (local_path, folder) and (local_file_path, project_id) parameter conventions.
        """
        path = local_path or kwargs.get("local_file_path")
        if not path:
            raise ValueError("upload_video requires a local file path.")

        target_folder = folder or kwargs.get("project_id", "")

        if _is_local():
            if "temp" in path:
                ext = os.path.splitext(path)[-1] or ".mp4"
                filename = f"{uuid.uuid4()}{ext}"
                dest_dir = os.path.join(settings.MEDIA_ROOT, "videos", str(user_id), str(target_folder))
                os.makedirs(dest_dir, exist_ok=True)
                dest_path = os.path.join(dest_dir, filename)
                shutil.copy2(path, dest_path)
                logger.info(f"[R2 LOCAL] USE_R2=False — saved temp video to permanent storage: {dest_path}")
                return dest_path
            logger.info(f"[R2 LOCAL] USE_R2=False — skipping upload, using local path: {path}")
            return path

        ext = os.path.splitext(path)[-1] or ".mp4"
        filename = f"{uuid.uuid4()}{ext}"
        parts = ["videos", str(user_id)]
        if target_folder:
            parts.append(str(target_folder))
        parts.append(filename)
        object_key = "/".join(parts)

        client = _get_r2_client()
        bucket = settings.CLOUDFLARE_R2_BUCKET_NAME

        logger.info(f"☁️  [R2] Uploading {path} → {bucket}/{object_key}")
        client.upload_file(path, bucket, object_key)
        logger.info(f"✅ [R2] Upload complete: {object_key}")
        return object_key

    @staticmethod
    def generate_presigned_url(object_key: str, expiration_seconds: int = 3600, request=None) -> str:
        """
        Generates a temporary presigned URL for a given R2 object key.

        When USE_R2=False, the object_key is the local absolute path and the
        URL is its /media/ URL, made absolute by ``absolute_media_url``:
        ``request`` is the request being answered, when there is one. An R2
        URL is already absolute and ignores it.
        """
        if _is_local():
            media_root = str(getattr(settings, 'MEDIA_ROOT', ''))
            if object_key.startswith(media_root):
                relative = object_key[len(media_root):].replace('\\', '/')
            else:
                relative = object_key.replace('\\', '/')
            media_url = getattr(settings, 'MEDIA_URL', '/media/')
            return absolute_media_url(f"{media_url.rstrip('/')}/{relative.lstrip('/')}", request)

        client = _get_r2_client()
        bucket = settings.CLOUDFLARE_R2_BUCKET_NAME

        url = client.generate_presigned_url(
            'get_object',
            Params={'Bucket': bucket, 'Key': object_key},
            ExpiresIn=expiration_seconds,
        )
        return url

    @staticmethod
    def download_file(bucket: str, object_key: str, local_path: str) -> None:
        """
        Downloads an R2 object to a local path.

        When USE_R2=False, object_key is already a local path — just copies it.
        """
        if _is_local():
            logger.info(f"[R2 LOCAL] USE_R2=False — copying {object_key} → {local_path}")
            if object_key != local_path:
                shutil.copy2(object_key, local_path)
            return

        client = _get_r2_client()
        logger.info(f"⬇️  [R2] Downloading {bucket}/{object_key} → {local_path}")
        client.download_file(bucket, object_key, local_path)
        logger.info(f"✅ [R2] Download complete: {local_path}")

    @staticmethod
    def delete_object(object_key: str) -> None:
        """Deletes an object from R2."""
        if _is_local():
            logger.info(f"[R2 LOCAL] Deleting local object: {object_key}")
            if os.path.exists(object_key):
                os.remove(object_key)
            return

        client = _get_r2_client(DELETE_CLIENT_CONFIG)
        bucket = settings.CLOUDFLARE_R2_BUCKET_NAME
        try:
            client.delete_object(Bucket=bucket, Key=object_key)
            logger.info(f"🗑️  [R2] Deleted: {object_key}")
        except ClientError as e:
            logger.error(f"❌ [R2] Delete failed for {object_key}: {type(e).__name__}")
            raise

    @staticmethod
    def copy_object(source_key: str, dest_key: str, bucket: str = None) -> None:
        """
        Copies an object to another key of the same bucket, server side
        (``CopyObject``): nothing is downloaded. With USE_R2=False the keys
        are local paths and the file is copied.
        """
        if _is_local():
            os.makedirs(os.path.dirname(dest_key) or '.', exist_ok=True)
            shutil.copyfile(source_key, dest_key)
            return

        bucket = bucket or settings.CLOUDFLARE_R2_BUCKET_NAME
        client = _get_r2_client(DELETE_CLIENT_CONFIG)
        client.copy_object(Bucket=bucket, Key=dest_key, CopySource={'Bucket': bucket, 'Key': source_key})
        logger.info("r2.copied")
