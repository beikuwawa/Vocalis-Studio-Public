// 主按钮（M5-c）：暖黄 CTA —— 每页唯一主操作。
//
// 规格：trainflow GUIDE §7.2 逐值（bg primary_warm、字 on_primary→primary_warm_text、
// 1px primary_warm_border、hover warm_hover+边同色、pressed warm_pressed、focus 2px
// warm_pressed、禁用 surface_alt/text_disabled/border）。品牌橙禁作页头 CTA
// （PROMPT 禁令：Do not use brand orange as the header CTA）。高 34（control.height）、
// 半径 md、字 caption semibold、水平 padding_h 12。零 JS：状态三元链。
import QtQuick
import Vocalis 1.0

Rectangle {
    id: btn
    property string label
    // 按钮字重（A/B 校准位，同 FxButton）：600 在 Windows 中文字族上会回退成 Bold
    property int labelWeight: Font.DemiBold
    // 透视板上的主按钮：玻璃面由 PerspectiveSlab 统一画，本按钮只留强调色面与文字
    //（每页唯一主操作的色相必须由内容层保住，玻璃板的染色只到边缘那一圈）。
    property bool glass: false
    signal activated()

    // 语义尺寸档（页面级统一规则）
    property string tier: "auto"
    readonly property int tierHeight: tier === "header" ? 30 : tier === "footer" ? 32 : Shell.theme.controlHeight
    readonly property int tierRadius: tier === "auto" ? Shell.theme.radiusMd : 7
    readonly property int tierMinWidth: tier === "footer" ? 96 : 0

    readonly property bool pressedOrHover: area.containsPress || area.containsMouse
    // 玻璃态没有实心面可以变灰，禁用只能整体减淡（与 FxButton 同一口径）。
    opacity: enabled ? 1 : 0.45
    Behavior on opacity {
        enabled: Shell.theme.animationsEnabled
        NumberAnimation { duration: Shell.theme.durationFast }
    }

    implicitWidth: Math.max(tierMinWidth, labelRow.implicitWidth + 2 * Shell.theme.spaceMd)
    implicitHeight: tierHeight
    radius: tierRadius
    activeFocusOnTab: true
    // 键盘焦点环优先于 hover/pressed 的描边。
    // 主按钮跟随强调色（accent 套）：原来是独立 warm 暖色组，导致用户换
    // 任何强调色主按钮都还是暖橙——「设置了紫但整页还是橙」的直接原因。
    // 描边用 pressed 深档（比 hover 深，压得住浅底）。
    border.width: activeFocus ? 2 : (area.containsPress ? 2 : 1)
    border.color: btn.activeFocus ? Shell.theme.focusRing
                  : !btn.enabled ? Shell.theme.border
                  : btn.glass && !!GlassBackdrop.layer ? "#A6FFFFFF"
                  : area.containsPress ? Shell.theme.accentPressed
                  : Shell.theme.accentHover
    // 玻璃态：本层不铺色面，色相由透视板的「有色玻璃」承担（见 PageHome 的
    // faceTint/faceBodyStrength），hover/按下才落一层半透明强调色做反馈。
    color: btn.glass ? (btn.pressedOrHover && btn.enabled
                        ? Qt.alpha(Shell.theme.accent, 0.30) : "transparent")
          : !btn.enabled ? Shell.theme.surfaceAlt
          : area.containsPress ? Shell.theme.accentPressed
          : area.containsMouse ? Shell.theme.accentHover
          : Shell.theme.accent

    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                || event.key === Qt.Key_Space) {
            btn.activated()
            event.accepted = true
        }
    }

    Row {
        id: labelRow
        anchors.centerIn: parent
        Text {
            text: btn.label
            // 玻璃态必须用正文墨色：白字压在淡紫玻璃上只有 1.8:1（实心强调色
            // 配白字也才 4.0:1）。text 令牌在深浅两套里都是可读侧，主题无关。
            color: btn.glass ? Shell.theme.text
                   : btn.enabled ? Shell.theme.onAccent : Shell.theme.textDisabled
            font.pixelSize: Shell.theme.fontCaption
            font.weight: btn.labelWeight
        }
    }

    MouseArea {
        id: area
        anchors.fill: parent
        hoverEnabled: true
        enabled: btn.enabled
        cursorShape: Qt.PointingHandCursor
        onClicked: {
            btn.forceActiveFocus()
            btn.activated()
        }
    }
}
