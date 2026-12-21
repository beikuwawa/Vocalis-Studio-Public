// 卡片阴影：单层 + 极低透明
import QtQuick
import Vocalis 1.0

Item {
    id: shadow
    property real cornerRadius: 12
    property bool available: true
    z: -1

    Rectangle {
        anchors.fill: parent
        anchors.leftMargin: -2
        anchors.rightMargin: -2
        anchors.topMargin: 1
        anchors.bottomMargin: -5
        radius: shadow.cornerRadius + 2
        color: Shell.theme.shadowColor
        opacity: shadow.available ? 0.035 : 0.012
    }
}
