"""
Borrar un proyecto con archivos locales (USE_R2=False) borra su video y su
proxy (hueco de #207): nada más los borraba, y un video pesa hasta 2 GB.

Solo los archivos de ese proyecto: nunca una ruta fuera de MEDIA_ROOT, ni un
archivo que otro proyecto todavía usa; después de que el borrado se confirma.
Con R2 no cambia nada.
"""
import os
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase, override_settings
from unittest.mock import patch
from django.urls import reverse
from rest_framework.test import APIClient

from apps.videos.models import VideoClip, VideoProject
from apps.videos.tests.fakes import FakeRedis
from apps.videos.tests.test_approved_segments_source import REDIS_CLIENT

User = get_user_model()


class ProjectLocalFilesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="borra", email="borra@test.com", password="pw")
        self.workspace = self.user.owned_workspaces.get()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.media = Path(folder.name) / "media"
        self.outside = Path(folder.name) / "afuera"
        (self.media / "videos" / "raw").mkdir(parents=True)
        self.outside.mkdir()
        settings = override_settings(MEDIA_ROOT=str(self.media), USE_R2=False)
        settings.enable()
        self.addCleanup(settings.disable)

    def file(self, name, folder=None):
        path = (folder or self.media / "videos" / "raw") / name
        path.write_bytes(b"video")
        return path

    def project(self, source="source.mp4", proxy="proxy.mp4", **fields):
        """As the ingestion leaves one with local files: the keys are the absolute paths."""
        source_path = self.file(source)
        return VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Con archivos",
            **{
                "status": VideoProject.Status.COMPLETED, "pipeline_stage": VideoProject.PipelineStage.COMPLETED,
                "source_file": f"videos/raw/{source}", "original_r2_key": str(source_path),
                "proxy_r2_key": str(self.file(proxy)) if proxy else None, **fields,
            },
        )

    def delete(self, project):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.delete(reverse("project-detail", args=[project.pk]))

    def files(self, folder=None):
        return sorted(path.name for path in (folder or self.media).rglob("*") if path.is_file())

    def test_its_video_and_its_proxy_go_with_it(self):
        project = self.project()
        other = self.project(source="otro.mp4", proxy="otro-proxy.mp4")

        self.assertEqual(self.delete(project).status_code, 204)

        self.assertFalse(VideoProject.objects.filter(pk=project.pk).exists())
        # Only its own: the other project keeps its files.
        self.assertEqual(self.files(), ["otro-proxy.mp4", "otro.mp4"])
        self.assertTrue(VideoProject.objects.filter(pk=other.pk).exists())

    def test_only_after_the_delete_commits(self):
        project = self.project()

        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.assertEqual(self.client.delete(reverse("project-detail", args=[project.pk])).status_code, 204)

        self.assertEqual(self.files(), ["proxy.mp4", "source.mp4"])  # a rollback here leaves the project whole
        for callback in callbacks:
            callback()
        self.assertEqual(self.files(), [])

    def test_a_refused_delete_keeps_them(self):
        project = self.project(status=VideoProject.Status.RENDERING)

        with patch(REDIS_CLIENT, return_value=FakeRedis()):
            self.assertEqual(self.delete(project).status_code, 409)

        self.assertEqual(self.files(), ["proxy.mp4", "source.mp4"])

    def test_never_a_path_outside_media_root(self):
        stray = self.file("ajeno.mp4", self.outside)
        link = self.media / "videos" / "raw" / "link.mp4"
        os.symlink(stray, link)
        folder = self.media / "videos" / "raw" / "carpeta"
        folder.mkdir()
        for key in (str(stray), f"{self.media}/videos/raw/../../../afuera/ajeno.mp4", str(link), str(folder),
                    "videos/raw/relativa.mp4", str(self.media)):
            with self.subTest(key=key):
                project = self.project(proxy=None, original_r2_key=key, proxy_r2_key=key)

                self.assertEqual(self.delete(project).status_code, 204)

                self.assertEqual(self.files(self.outside), ["ajeno.mp4"])
                self.assertTrue(os.path.islink(link))
                self.assertTrue(folder.is_dir())
        self.assertTrue(self.media.is_dir())

    def test_a_file_another_project_uses_stays(self):
        """The demo's fixtures and old rows may share one: it goes with the last project that uses it."""
        first = self.project()
        second = VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Comparte",
            status=VideoProject.Status.COMPLETED, pipeline_stage=VideoProject.PipelineStage.COMPLETED,
            source_file=first.source_file.name, original_r2_key=first.original_r2_key, proxy_r2_key=first.proxy_r2_key,
        )

        self.assertEqual(self.delete(first).status_code, 204)
        self.assertEqual(self.files(), ["proxy.mp4", "source.mp4"])

        self.assertEqual(self.delete(second).status_code, 204)
        self.assertEqual(self.files(), [])

    def test_a_file_a_clip_or_another_spelling_of_its_path_uses_stays(self):
        """Review of #219: the rows are compared as paths, and a clip's file counts too."""
        raw = self.media / "videos" / "raw"
        first = self.project()
        other = self.project(source="otro.mp4", proxy=None, proxy_r2_key=f"{raw}/../raw/proxy.mp4")
        VideoClip.objects.create(
            project=other, title="Clip", start_time=0, end_time=5, s3_object_key=str(raw / "source.mp4"),
        )

        self.assertEqual(self.delete(first).status_code, 204)

        self.assertEqual(self.files(), ["otro.mp4", "proxy.mp4", "source.mp4"])

    def test_a_deleted_workspace_takes_them_too(self):
        self.project()

        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                self.workspace.delete()

        self.assertFalse(VideoProject.objects.exists())

        self.assertEqual(self.files(), [])

    def test_a_file_that_is_gone_or_cannot_be_deleted_never_fails_the_delete(self):
        project = self.project()
        os.remove(self.media / "videos" / "raw" / "source.mp4")

        self.assertEqual(self.delete(project).status_code, 204)

        self.assertEqual(self.files(), [])

    @override_settings(USE_R2=True)
    def test_with_r2_nothing_changes(self):
        project = self.project(original_r2_key="videos/1/source.mp4", proxy_r2_key="videos/1/proxy.mp4")

        self.assertEqual(self.delete(project).status_code, 204)

        self.assertEqual(self.files(), ["proxy.mp4", "source.mp4"])
