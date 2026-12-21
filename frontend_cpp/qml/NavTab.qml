// 页签按钮（M3）：常量二选一用三元，成套切换用 State（frontend_qml.md §3 规则 1/7）。
//
// 不用 Button + 自定义 background/global 样式：页签只有「选中 / 未选中 / 悬停」三态，
// 一个 Rectangle + HoverHandler 的绑定成本比 Controls 的样式解析低得多，
// 也不会把 Controls 的调色板拖进来。
import QtQuick
import Vocalis 1.0

Item {
    id: tab
    property string label
    property bool selected: false
    signal triggered()

    implicitWidth: labelText.implicitWidth + 28
    implicitHeight: 34
    activeFocusOnTab: true

    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                || event.key === Qt.Key_Space) {
            tab.triggered()
            event.accepted = true
        }
    }

    HoverHandler { id: hover }

    Rectangle {
        anchors.fill: parent
        radius: Shell.theme.radiusMd
        color: tab.selected ? Shell.theme.hover
                            : (hover.hovered ? Shell.theme.surfaceAlt : "transparent")
        border.width: activeFocus ? 2 : 0
        border.color: Shell.theme.focusRing
        Behavior on color {
            ColorAnimation {
                duration: Shell.theme.durationFast
                easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
            }
        }
    }

    Text {
        id: labelText
        anchors.centerIn: parent
        text: tab.label
        font.pixelSize: Shell.theme.fontBody
        font.weight: tab.selected ? Font.DemiBold : Font.Normal
        color: tab.selected ? Shell.theme.accent : Shell.theme.textSecondary
    }

    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: {
            tab.forceActiveFocus()
            tab.triggered()
        }
    }
}
