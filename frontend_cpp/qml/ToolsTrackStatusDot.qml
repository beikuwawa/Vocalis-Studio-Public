import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

Rectangle {
    id: dot
    required property string audioStatus
    readonly property string statusLabel: I18n.language && audioStatus
        ? I18n.text(audioStatus === "not_generated" ? "tools.audio_status.not_imported"
                                                    : "production.audio_status." + audioStatus) : ""
    implicitWidth: 8
    implicitHeight: 8
    radius: width / 2
    color: audioStatus === "exported" ? Shell.theme.success
         : audioStatus === "not_exported" ? Shell.theme.warning
         : audioStatus === "not_generated" ? Shell.theme.danger : "transparent"
    Accessible.description: statusLabel
    HoverHandler { id: hover }
    ToolTip.visible: hover.hovered && statusLabel.length > 0
    ToolTip.text: statusLabel
}
