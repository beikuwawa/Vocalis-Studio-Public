// 状态点 + 文字
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

RowLayout {
    id: badge
    property string text: ""
    // "ready" | "active" | "idle" | "issue"
    property string state: "idle"
    property bool monoText: false

    readonly property color dotColor: state === "ready" ? Shell.theme.success
                                     : state === "active" ? Shell.theme.accent
                                     : state === "issue" ? Shell.theme.failure
                                                          : Shell.theme.textSecondary

    spacing: 6
    Layout.alignment: Qt.AlignVCenter
    visible: text !== ""

    Rectangle {
        Layout.preferredWidth: 6
        Layout.preferredHeight: 6
        radius: 3
        color: badge.dotColor
        Layout.alignment: Qt.AlignVCenter
    }
    Text {
        text: badge.text
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        font.family: badge.monoText ? "Consolas" : ""
        Layout.alignment: Qt.AlignVCenter
    }
}
