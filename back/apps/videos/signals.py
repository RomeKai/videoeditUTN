"""
Social metadata dispatch (ADR-013): a ScheduledPost gets its caption and
hashtags generated right after it is created, once the clip and the platform
are known. Only for projects that asked (and paid) for SEO.
"""

import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_delete
from django.dispatch import receiver

from .models import BrandKit, ScheduledPost, VideoProject

logger = logging.getLogger(__name__)


def seo_requested(project):
    """
    True when the project asked for SEO (``metadata['use_seo']``, charged by
    PricingEngine at creation) and the workspace plan includes it. No plan means
    no plan limits, as in PricingEngine.
    """
    if (project.metadata or {}).get('use_seo') is not True:
        return False
    plan = project.workspace.subscription_plan
    return plan is None or bool(plan.has_seo_optimization)


def queue_post_seo(post_id, regenerate=False):
    """
    Queues process_video_seo once the current transaction commits, so the task
    always finds the post. A broker error is logged and never undoes the post.

    Marks the request first (`seo_requested_at`): the API shows the post as
    `seo_status: "pending"` until the task stores the text or fails, and it is
    what the per-workspace limit of services/scheduled_posts.py counts. The
    database's clock (STATEMENT_TIMESTAMP() on PostgreSQL), in the caller's
    transaction: "Regenerar" calls this holding the post's row lock, and a
    text PATCH stamps `text_edited_at` the same way, so the two follow the
    order in which they held the post (process_video_seo compares them).
    """
    from django.db.models.functions import Now

    ScheduledPost.objects.filter(pk=post_id).update(seo_requested_at=Now())
    # The request this send serves, as the database stamped it (the row is locked by that UPDATE):
    # a broker that refuses it ends this one, never a «Regenerar» that lands meanwhile.
    requested = ScheduledPost.objects.filter(pk=post_id).values_list('seo_requested_at', flat=True).first()

    def _send():
        from .tasks import process_video_seo

        try:
            if regenerate:
                process_video_seo.apply_async(args=[str(post_id)], kwargs={'regenerate': True})
            else:
                process_video_seo.delay(str(post_id))
        except Exception as exc:
            logger.error(
                "seo.dispatch_failed post_id=%s error=%s", post_id, type(exc).__name__,
            )
            # Nothing is generating it: a failure of the text, as if the task had failed (the request
            # ends, "Regenerar" works again, an earlier text stays). Without that, a post with no text
            # of its own would read `seo_status: "none"` and go out empty on the next dispatch. A post
            # that FAILED to publish keeps that failure (_fail_seo_post): its request ends.
            from .services.scheduled_posts import SEO_DISPATCH_FAILED_CODE
            from .tasks.social import _fail_seo_post

            _fail_seo_post(post_id, SEO_DISPATCH_FAILED_CODE, cutoff=requested)
            return
        logger.info("seo.dispatched post_id=%s regenerate=%s", post_id, regenerate)

    transaction.on_commit(_send)


@receiver(post_save, sender=ScheduledPost, dispatch_uid='videos.scheduled_post_seo')
def generate_seo_for_new_post(sender, instance, created, raw=False, **kwargs):
    if not created or raw:
        return  # edits never re-generate; fixtures never call the provider
    if getattr(instance, 'seo_decided', False):
        return  # the API already asked for it or not (services/scheduled_posts.create_posts)
    if instance.generated_caption and instance.generated_hashtags:
        return  # the caller already wrote them
    if instance.status in (
        ScheduledPost.Status.PROCESSING, ScheduledPost.Status.PUBLISHED, ScheduledPost.Status.FAILED,
    ):
        return  # going out, out, or created already failed: its text is not generated
    if not seo_requested(instance.video_clip.project):
        return
    queue_post_seo(instance.pk)


@receiver(pre_delete, sender=BrandKit, dispatch_uid='videos.brand_kit_rendered_style')
def keep_rendered_style_of_a_deleted_kit(sender, instance, **kwargs):
    """
    The render applies the kit (documents/ia/06): before a kit goes, the clips of its projects
    keep the style their file has, so they read ``style_outdated`` once the project has no kit.
    """
    from .services import brand_kit_service

    brand_kit_service.keep_rendered_style_of_projects(instance)


@receiver(post_delete, sender=BrandKit)
def delete_brand_kit_files(sender, instance, **kwargs):
    """
    A deleted kit takes its files with it, once the delete commits. A signal,
    so it also covers the admin and the cascade of a deleted workspace.
    """
    from .services import brand_kit_service

    brand_kit_service.delete_files_on_commit(instance.pk, brand_kit_service.stored_files(instance))


@receiver(post_delete, sender=VideoProject, dispatch_uid='videos.project_local_files')
def delete_project_local_files(sender, instance, **kwargs):
    """
    With local files (USE_R2=False), a deleted project takes its video and its
    proxy with it, once the delete commits. A signal, like the brand kit's: it
    covers the API, the admin and the cascade of a deleted workspace.
    """
    from .services.storage_service import delete_project_local_files_on_commit

    try:
        delete_project_local_files_on_commit(instance)
    except Exception as exc:  # the files stay; the delete goes on
        logger.warning("project.file_cleanup_failed project_id=%s error=%s", instance.pk, type(exc).__name__)
