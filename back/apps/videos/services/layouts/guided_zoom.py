"""
Layout ``guided_zoom`` («Zoom guiado (IA)»): the frame pans and zooms to the
text on screen that is being named. The logic is in ``services/guided_zoom``.
"""

from typing import Optional, Sequence

from apps.videos.services.guided_zoom.camera import CameraPath, Frame, build_path
from apps.videos.services.guided_zoom.render import plan, render_window

from .interface import BaseLayout


class GuidedZoomLayout(BaseLayout):
    spoken_words: Optional[Sequence[dict]] = None

    def set_spoken_words(self, words: Optional[Sequence[dict]]):
        """The transcript words of the clip: ``{text, start, end}`` with seconds from its start."""
        self.spoken_words = list(words or [])

    def camera_path(self, clip) -> CameraPath:
        frame = Frame(src_w=int(clip.w), src_h=int(clip.h), target_w=self.target_w, target_h=self.target_h)
        spans = plan(clip, self.spoken_words, static=self.static)
        return build_path(spans, frame, float(clip.duration or 0))

    def apply(self, clip):
        target_w, target_h = self.target_w, self.target_h
        path = self.camera_path(clip)

        def zoomed(get_frame, t):
            return render_window(get_frame(t), path.at(t), target_w, target_h)

        return clip.transform(zoomed)
