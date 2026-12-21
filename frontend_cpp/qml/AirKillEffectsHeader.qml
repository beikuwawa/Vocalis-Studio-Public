import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: root
    required property var controller
    Rectangle { width: parent.width; height: 1; color: Shell.theme.border }
    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 8
        anchors.rightMargin: 8
        Text {
            text: "击杀音效"
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontBody
            font.bold: true
        }
        FxButton {
            objectName: root.visible ? "airKillAdd" : ""
            label: qsTr("＋ 新建")
            compact: true
            Accessible.name: qsTr("新建击杀音效")
            enabled: root.controller.killEffectCount < 10 && !root.controller.selectionLocked
            onActivated: root.controller.createKillEffect()
        }
        Item { Layout.fillWidth: true }
    }
}
