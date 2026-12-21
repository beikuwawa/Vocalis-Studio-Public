"""Widgets application entry point for shared ASR result adoption."""

from PySide6.QtWidgets import QApplication

from voicepack_backend.annotation_coordinator import AnnotationCoordinator
from voicepack_backend.annotations import AnnotationError


def get_annotation_coordinator(manager=None):
    app = QApplication.instance()
    if app is None:
        raise AnnotationError('标注协调器需要QApplication')
    coordinator = getattr(app, "_voicewt_annotation_coordinator", None)
    if coordinator is not None and manager is not None and coordinator.manager is not manager:
        coordinator._startup.stop()
        try:
            coordinator.manager.record_changed.disconnect(coordinator._task_changed)
        except RuntimeError:
            pass
        coordinator.deleteLater()
        coordinator = None
    if coordinator is None:
        from voicepack_ui.gsv_task_manager import get_task_manager
        coordinator = AnnotationCoordinator(manager or get_task_manager(), app)
        app._voicewt_annotation_coordinator = coordinator
    return coordinator
