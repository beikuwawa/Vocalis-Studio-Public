"""Four executable choices; archived selections are visible, never selectable."""

from voicepack_backend.ui_i18n import localize_message

from PySide6.QtCore import QSignalBlocker, Qt

from voicepack_backend.version_policy import (
    KNOWN_VERSIONS, SUPPORTED_VERSIONS, version_unavailable_reason,
)


def restore_version_choice(combo, version):
    """Restore a saved selection without silently replacing a retired model."""
    if version not in KNOWN_VERSIONS:
        raise ValueError(version_unavailable_reason(version))
    blocker = QSignalBlocker(combo)
    combo.clear()
    for supported in SUPPORTED_VERSIONS:
        combo.addItem(supported, supported)
    if version not in SUPPORTED_VERSIONS:
        combo.addItem(version, version)
        index = combo.count() - 1
        combo.setItemData(index, localize_message(version_unavailable_reason(version)), Qt.ItemDataRole.ToolTipRole)
        combo.model().item(index).setEnabled(False)
    combo.setCurrentIndex(combo.findData(version))
    combo.setToolTip(localize_message(version_unavailable_reason(version)))
    del blocker
