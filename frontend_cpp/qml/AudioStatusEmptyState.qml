import QtQuick
import Vocalis 1.0

Column {
    id: emptyState
    required property var controller
    spacing: 8
    Text {
        width: parent.width
        text: I18n.text("production.audio_status.empty")
                  .arg(I18n.text(emptyState.controller.toolsWorkflow && emptyState.controller.audioFilter === "not_generated"
                                 ? "tools.audio_status.not_imported" : "production.audio_status." + emptyState.controller.audioFilter))
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontBody
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignHCenter
    }
    FxButton {
        anchors.horizontalCenter: parent.horizontalCenter
        objectName: "productionAudioViewAll"
        compact: true
        focusOnClick: false
        label: I18n.text("production.audio_status.view_all")
        onActivated: emptyState.controller.setAudioFilter("all")
    }
}
