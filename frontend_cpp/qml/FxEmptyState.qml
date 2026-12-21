// 只负责排版；文案与动作由调用方给
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: empty
    property string text: ""
    default property alias actions: actionSlot.data

    Layout.fillWidth: true
    implicitHeight: Math.max(96, inner.implicitHeight + 32)
    radius: Shell.theme.radiusLg
    color: Shell.theme.surface
    border.width: 1
    border.color: Shell.theme.borderStrong
    // 虚线用 Qt 的 BorderImage 太重；「低对比实线 + 浅底」等价表达
    opacity: 1

    ColumnLayout {
        id: inner
        anchors.centerIn: parent
        width: Math.max(0, empty.width - 48)
        spacing: Shell.theme.spaceSm

        Text {
            Layout.fillWidth: true
            text: empty.text
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
        }
        RowLayout {
            id: actionSlot
            Layout.alignment: Qt.AlignHCenter
            spacing: Shell.theme.spaceSm
        }
    }
}
