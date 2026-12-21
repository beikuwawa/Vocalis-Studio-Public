import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

Rectangle {
    id: action
    property string label
    signal activated()
    implicitWidth: Math.max(48, actionLabel.implicitWidth + 20)
    implicitHeight: 28
    radius: 6
    color: enabled ? (actionMouse.containsPress ? Shell.theme.tint : Shell.theme.elevated) : Shell.theme.surfaceAlt
    border.width: activeFocus ? 2 : 1
    border.color: activeFocus ? Shell.theme.focusRing : Shell.theme.borderStrong
    activeFocusOnTab: true
    Accessible.role: Accessible.Button
    Accessible.name: label
    Text {
        id: actionLabel
        anchors.fill: parent
        anchors.margins: 5
        text: action.label
        textFormat: Text.PlainText
        color: action.enabled ? Shell.theme.text : Shell.theme.textDisabled
        font.pixelSize: 12
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    ToolTip.visible: actionMouse.containsMouse
    ToolTip.text: label
    Keys.onPressed: function(event) {
        if (event.modifiers & (Qt.ControlModifier | Qt.ShiftModifier)) return
        if (action.enabled && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space)) {
            action.activated()
            event.accepted = true
        }
    }
    MouseArea {
        id: actionMouse
        anchors.fill: parent
        enabled: action.enabled
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: function(mouse) {
            if (mouse.modifiers & (Qt.ControlModifier | Qt.ShiftModifier)) return
            action.forceActiveFocus()
            action.activated()
        }
    }
}
