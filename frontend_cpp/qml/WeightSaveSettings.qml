import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

ColumnLayout {
    id: panel
    spacing: 12
    Text {
        Layout.fillWidth: true
        text: I18n.text("training.weights.settings_title")
        color: Shell.theme.text; font.pixelSize: Shell.theme.fontSubtitle; font.weight: Font.DemiBold
        wrapMode: Text.Wrap
    }
    FxComboBox {
        objectName: "weightSaveMode"
        Layout.fillWidth: true
        model: [I18n.text("training.weights.auto"), I18n.text("training.weights.manual")]
        currentIndex: Shell.settings.weightSaveMode === "auto" ? 0 : Shell.settings.weightSaveMode === "manual" ? 1 : -1
        label: currentIndex < 0 ? I18n.text("training.weights.legacy_summary") : model[currentIndex]
        enabled: Shell.settings.loaded && !Shell.settings.busy
        onActivated: function(index) { Shell.settings.setWeightSaveMode(index === 0 ? "auto" : "manual") }
    }
    Text {
        Layout.fillWidth: true
        text: I18n.text(Shell.settings.weightSaveMode === "manual" ? "training.weights.manual_hint" : "training.weights.policy_hint")
        color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption; wrapMode: Text.Wrap
    }
    Text {
        Layout.fillWidth: true
        text: I18n.text("training.weights.final_hint")
        color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption; wrapMode: Text.Wrap
    }
}
