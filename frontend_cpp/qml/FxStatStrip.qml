// 读数条：卡片里的「大号数字 + 小标签」格子
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: strip
    property var cells: []
    Layout.fillWidth: true
    visible: cells.length > 0
    implicitHeight: 62
    radius: Shell.theme.radiusMd + 1
    color: Shell.theme.surfaceAlt
    border.width: 1
    border.color: Shell.theme.border

    Row {
        anchors.fill: parent
        anchors.leftMargin: 14
        anchors.rightMargin: 14
        spacing: 26

        Repeater {
            model: strip.cells
            delegate: Item {
                id: cell
                required property var modelData
                height: parent.height
                width: cellColumn.implicitWidth

                Column {
                    id: cellColumn
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 1

                    Text {
                        text: cell.modelData.value
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontSubtitle
                        font.weight: Font.DemiBold
                        font.family: "Consolas"
                    }
                    Text {
                        text: cell.modelData.label
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                    }
                }
            }
        }
    }
}
