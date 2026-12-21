// 布尔开关（M5.3）：页头「失败态预览」用的胶囊开关。
//
// 为什么自研：Controls.Basic 的 Switch 带自己的默认字号/配色，会绕过主题令牌；
// 本组件只用 theme 令牌画轨道与滑块，位置经 Behavior 动画，零 JS。
// enabled 直接用 Item 的（不再自声明遮蔽）：Item.enabled=false 时事件系统根本
// 不派发点击/按键，父容器成组禁用也能传导进来；这里只负责视觉减淡。
import QtQuick
import Vocalis 1.0

Rectangle {
    id: control
    property bool checked: false
    property int animationDuration: Shell.theme.durationFast
    signal toggled(bool on)
    // 读屏名由调用方给（开关本体不带业务文案）。
    property string accessibleName: ""

    implicitWidth: 44
    implicitHeight: 24
    radius: height / 2
    activeFocusOnTab: true
    color: checked ? Shell.theme.stageSelected : Shell.theme.surfaceAlt
    border.width: activeFocus ? 2 : 1
    border.color: activeFocus ? Shell.theme.focusRing
                              : (checked ? Shell.theme.accentPressed : Shell.theme.borderStrong)
    opacity: enabled ? 1.0 : 0.5

    Accessible.role: Accessible.CheckBox
    Accessible.name: control.accessibleName
    Accessible.checked: control.checked
    Accessible.checkable: true
    Accessible.focusable: true

    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                || event.key === Qt.Key_Space) {
            control.toggled(!control.checked)
            event.accepted = true
        }
    }

    Rectangle {
        x: control.checked ? control.width - width - 3 : 3
        anchors.verticalCenter: parent.verticalCenter
        width: 18
        height: 18
        radius: 9
        color: Shell.theme.surface
        border.width: 1
        border.color: control.checked ? Shell.theme.accentPressed : Shell.theme.borderStrong
        Behavior on x {
            NumberAnimation { duration: control.animationDuration; easing.type: Easing.OutCubic }
        }
    }

    TapHandler {
        acceptedButtons: Qt.LeftButton
        onTapped: {
            control.forceActiveFocus()
            control.toggled(!control.checked)
        }
    }
}
