"""Land result adoption reuses the existing serial, application-owned adapter."""
from PySide6.QtWidgets import QApplication

from .air_coordinator import AirResultCoordinator


class LandResultCoordinator(AirResultCoordinator):
    def _context(self, parameters):
        return parameters.get("land_context")

    def _adopter(self):
        from voicepack_backend.land_voicepack import adopt_generated_result
        return adopt_generated_result

    def dispose(self):
        super().dispose()
        if getattr(self.manager, "_land_result_coordinator", None) is self:
            delattr(self.manager, "_land_result_coordinator")


def get_land_coordinator(manager):
    app = QApplication.instance()
    if app is None:
        raise RuntimeError("陆战成果协调器需要已启动的 QApplication")
    coordinator = getattr(manager, "_land_result_coordinator", None)
    if coordinator is None or coordinator._closed:
        coordinator = LandResultCoordinator(manager, app)
        manager._land_result_coordinator = coordinator
        app.aboutToQuit.connect(coordinator.dispose)
    return coordinator
