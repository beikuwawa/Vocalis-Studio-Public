import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

Rectangle {
    id: badge
    required property string audioStatus
    readonly property color tone: audioStatus === "exported" ? Shell.theme.success
                                : audioStatus === "not_exported" ? Shell.theme.warning
                                : Shell.theme.textSecondary
    implicitWidth: label.implicitWidth + 10
    implicitHeight: label.implicitHeight + 4
    radius: 4
    color: Qt.tint(Shell.theme.surface, Qt.rgba(tone.r, tone.g, tone.b, 0.12))
    ToolTip.visible: hover.hovered && label.truncated
    ToolTip.text: label.text
    HoverHandler { id: hover }
    Text {
        id: label
        anchors.fill: parent
        anchors.leftMargin: 5
        anchors.rightMargin: 5
        verticalAlignment: Text.AlignVCenter
        text: badge.audioStatus ? I18n.text("production.audio_status." + badge.audioStatus) : ""
        textFormat: Text.PlainText
        color: badge.tone
        font.pixelSize: Shell.theme.fontCaption
        elide: Text.ElideRight
    }
}
