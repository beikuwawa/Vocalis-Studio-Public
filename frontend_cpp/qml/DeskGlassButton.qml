// 音频调度台按钮
import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

Button {
    id: control
    property alias label: control.text
    // 按钮字重（A/B 校准位，同 FxButton/PrimaryButton）：默认 Medium
    property int labelWeight: Font.DemiBold
    property bool compact: false
    property bool emphasized: false
    property bool dismissGlyph: false
    signal activated()
    onClicked: activated()
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.name: text
    horizontalPadding: compact ? 9 : 12
    verticalPadding: 4
    implicitWidth: dismissGlyph ? implicitHeight : contentItem.implicitWidth + horizontalPadding * 2
    implicitHeight: compact ? 28 : 30
    opacity: enabled ? 1 : 0.45
    background: Rectangle {
        id: lens
        radius: 7
        color: control.emphasized
               ? (control.down ? Shell.theme.accentPressed
                  : control.hovered ? Shell.theme.accentHover : Shell.theme.accent)
               : (control.down ? Shell.theme.surfaceAlt
                  : control.hovered ? Shell.theme.tint : Shell.theme.surface)
        border.width: control.visualFocus ? 2 : 1
        border.color: control.visualFocus ? Shell.theme.focusRing
                      : control.emphasized ? Shell.theme.accent
                      : control.hovered ? Shell.theme.borderStrong : Shell.theme.border
    }
    contentItem: Item {
        implicitWidth: control.dismissGlyph ? 14 : caption.implicitWidth
        implicitHeight: caption.implicitHeight
        Text {
            id: caption
            anchors.centerIn: parent
            visible: !control.dismissGlyph
            text: control.text
            textFormat: Text.PlainText
            color: control.emphasized ? Shell.theme.onAccent : Shell.theme.text
            font.pixelSize: 11
            font.weight: control.labelWeight
        }
        Repeater {
            model: control.dismissGlyph ? [-45, 45] : []
            Rectangle {
                required property int modelData
                anchors.centerIn: parent
                width: 13; height: 1.5; radius: 1; color: Shell.theme.text
                rotation: modelData
            }
        }
    }
}
