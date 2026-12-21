// 失败条（M5-c）：failure_tint 底 + 1px failure_border + 圆角 md。
//
// 规格：trainflow GUIDE §9.2 逐值——左侧 22px 圆形「!」（failure 底白字）、标题
// failure 色 semibold caption、右侧动作按钮（珊瑚描边，可选；不传 actionLabel
// 即无动作位）。零 JS：handler 单赋值；可见性绑定 actionLabel !== ""。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: bar
    property string text
    property string actionLabel: ""
    property bool actionEnabled: true
    signal actionTriggered()

    Layout.fillWidth: true
    implicitHeight: 46
    radius: Shell.theme.radiusMd
    color: Shell.theme.failureTint
    border.width: 1
    border.color: Shell.theme.failureBorder

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: Shell.theme.spaceMd
        anchors.rightMargin: Shell.theme.spaceXs
        spacing: Shell.theme.spaceSm

        Rectangle {
            Layout.preferredWidth: 22
            Layout.preferredHeight: 22
            radius: 11
            color: Shell.theme.failure
            Text {
                anchors.centerIn: parent
                text: "!"
                color: "#ffffff"
                font.pixelSize: Shell.theme.fontCaption
                font.weight: Font.Bold
            }
        }
        Text {
            Layout.fillWidth: true
            text: bar.text
            color: Shell.theme.failure
            font.pixelSize: Shell.theme.fontCaption
            font.weight: Font.DemiBold
            elide: Text.ElideRight
        }
        FxButton {
            visible: bar.actionLabel !== ""
            enabled: bar.actionEnabled
            label: bar.actionLabel
            onActivated: bar.actionTriggered()
        }
        Item { Layout.preferredWidth: 2 }
    }
}
