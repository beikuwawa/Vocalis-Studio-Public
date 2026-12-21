pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

RowLayout {
    id: controls
    required property var controller
    readonly property string batchLabel: I18n.language ? I18n.text("production.batch.title") : ""
    readonly property string countLabel: I18n.language ? I18n.text("production.batch.count") : ""
    spacing: Shell.theme.spaceSm

    Text {
        text: controls.batchLabel
        color: Shell.theme.text
        font.pixelSize: Shell.theme.fontCaption
    }
    FxSwitch {
        objectName: controls.visible ? "productionBatchToggle" : ""
        accessibleName: controls.batchLabel
        animationDuration: Shell.theme.animationsEnabled ? Shell.theme.durationFast : 0
        checked: controls.controller.batchEnabled
        onToggled: function(on) { controls.controller.batchEnabled = on }
    }
    Text {
        visible: controls.controller.batchEnabled
        text: controls.countLabel
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
    }
    FxComboBox {
        objectName: controls.visible ? "productionBatchCount" : ""
        visible: controls.controller.batchEnabled
        Layout.preferredWidth: 64
        Layout.preferredHeight: Shell.theme.controlHeightSm
        accessibleName: controls.countLabel
        label: String(controls.controller.batchCount)
        model: ["2", "3", "4", "5", "6", "7", "8", "9", "10"]
        currentIndex: controls.controller.batchCount - 2
        motionEnabled: Shell.theme.animationsEnabled
        onActivated: function(index) { controls.controller.batchCount = index + 2 }
    }
}
