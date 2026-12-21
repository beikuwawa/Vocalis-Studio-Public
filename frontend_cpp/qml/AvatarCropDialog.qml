// Square drag/zoom crop; confirmation changes only the local profile draft.
//
// 外壳用 FxDialog（遮罩 + 圆角卡 + 标题/说明/动作区），
// 裁剪遮罩、拖拽与缩放交互原样保留在内容体里。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

FxDialog {
    id: cropDialog
    objectName: "settingsAvatarCropDialog"
    width: Math.min(430, Overlay.overlay.width - 32)
    height: Math.min(480, Overlay.overlay.height - 32)
    closePolicy: Popup.CloseOnEscape
    title: I18n.text("settings.crop_title")
    description: I18n.text("settings.crop_hint")
    onClosed: { if (Shell.settings.cropVisible) Shell.settings.cancelAvatarCrop() }

    Item {
        id: cropArea
        objectName: "settingsAvatarCropArea"
        Layout.fillWidth: true
        Layout.fillHeight: true
        implicitHeight: 220
        clip: true
        activeFocusOnTab: true
        readonly property real side: Math.max(1, Math.min(width, height) - 16)
        readonly property real scale: side * Shell.settings.cropZoom / Math.max(1, Math.min(Shell.settings.cropSourceWidth, Shell.settings.cropSourceHeight))
        readonly property real imageStep: Math.min(Shell.settings.cropSourceWidth, Shell.settings.cropSourceHeight) / Math.max(1, Shell.settings.cropZoom) / 100
        Rectangle { anchors.fill: parent; color: Shell.theme.surfaceAlt }
        Image {
            visible: !Shell.settings.cropBusy && Shell.settings.cropSourceUrl.toString() !== ""
            source: Shell.settings.cropSourceUrl
            asynchronous: true
            cache: false
            width: Shell.settings.cropSourceWidth * cropArea.scale
            height: Shell.settings.cropSourceHeight * cropArea.scale
            x: cropArea.width / 2 - Shell.settings.cropCenterX * cropArea.scale
            y: cropArea.height / 2 - Shell.settings.cropCenterY * cropArea.scale
        }
        Rectangle { x: 0; y: 0; width: parent.width; height: (parent.height - cropArea.side) / 2; color: "#66231d18" }
        Rectangle { x: 0; y: (parent.height + cropArea.side) / 2; width: parent.width; height: (parent.height - cropArea.side) / 2; color: "#66231d18" }
        Rectangle { x: 0; y: (parent.height - cropArea.side) / 2; width: (parent.width - cropArea.side) / 2; height: cropArea.side; color: "#66231d18" }
        Rectangle { x: (parent.width + cropArea.side) / 2; y: (parent.height - cropArea.side) / 2; width: (parent.width - cropArea.side) / 2; height: cropArea.side; color: "#66231d18" }
        Rectangle { anchors.centerIn: parent; width: cropArea.side; height: cropArea.side; color: "transparent"; border.color: cropArea.activeFocus ? Shell.theme.accent : Shell.theme.surface; border.width: 2 }
        Text { anchors.centerIn: parent; visible: Shell.settings.cropBusy; text: I18n.text("settings.crop_loading"); color: Shell.theme.text }
        MouseArea {
            anchors.fill: parent
            enabled: !Shell.settings.cropBusy
            cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
            property real lastX: 0
            property real lastY: 0
            onPressed: function(mouse) { cropArea.forceActiveFocus(); lastX = mouse.x; lastY = mouse.y }
            onPositionChanged: function(mouse) {
                if (!pressed) return
                Shell.settings.moveAvatarCrop((lastX - mouse.x) / cropArea.scale, (lastY - mouse.y) / cropArea.scale)
                lastX = mouse.x; lastY = mouse.y
            }
        }
        Keys.onLeftPressed: Shell.settings.moveAvatarCrop(-imageStep, 0)
        Keys.onRightPressed: Shell.settings.moveAvatarCrop(imageStep, 0)
        Keys.onUpPressed: Shell.settings.moveAvatarCrop(0, -imageStep)
        Keys.onDownPressed: Shell.settings.moveAvatarCrop(0, imageStep)
    }
    Text { Layout.fillWidth: true; visible: Shell.settings.cropError !== ""; text: Shell.settings.cropError; textFormat: Text.PlainText; color: Shell.theme.danger; wrapMode: Text.Wrap }
    RowLayout {
        Layout.fillWidth: true
        Text { text: I18n.text("settings.crop_zoom"); color: Shell.theme.text }
        Slider { objectName: "settingsAvatarZoom"; Layout.fillWidth: true; from: 1; to: 4; stepSize: 0.01; wheelEnabled: false; value: Shell.settings.cropZoom; enabled: !Shell.settings.cropBusy; onMoved: Shell.settings.setCropZoom(value) }
    }
    actions: [
        FxButton { label: Shell.settings.labelCancel; onActivated: Shell.settings.cancelAvatarCrop() },
        PrimaryButton { objectName: "settingsAvatarUseCrop"; label: I18n.text("settings.crop_use"); enabled: !Shell.settings.cropBusy && Shell.settings.cropSourceUrl.toString() !== "" && Shell.settings.cropError === ""; onActivated: Shell.settings.acceptAvatarCrop() }
    ]
    Connections {
        target: Shell.settings
        function onCropChanged() { if (Shell.settings.cropVisible && !cropDialog.opened) cropDialog.open(); else if (!Shell.settings.cropVisible && cropDialog.opened) cropDialog.close() }
    }
}
