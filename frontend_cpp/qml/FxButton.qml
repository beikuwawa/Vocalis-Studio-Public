// 按钮四式（M4.1-D）：外观页「按钮动画效果」选择的次级按钮统一样式。
//
// 规格：settings_preview.html ap-ab 基座 + ab3/ab8/ab10/ab15（参数逐值）：
// - 描边生长（0）：底 surfaceAlt 字 text → hover 透明底字 accentText，
//   右上竖/横 + 左下竖/横 2px 描边生长 300ms
// - 四线描边（1）：底 tint 字 text → hover 透明底字 accentText，
//   右下竖/横 + 左上竖/横
// - 圆形浸染（2）：底 surfaceAlt 字 text → hover 字 onAccent，
//   中心 scale 0→1 浸染 300ms（accent→accent-pressed 渐变）
// - 横扫填充（3 默认）：底 tint 字 text → hover 字 onAccent，
//   右起 width 0→100% 填充 300ms
// 基座：border 1px border-strong、radius 10。全部 300ms CSS ease。
// 零 JS：hover 态三元 + Behavior；颜色全走主题代币。
import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

Rectangle {
    id: fxButton
    property string label
    // 按钮字重（A/B 校准位）：设计 CSS 的 600 在 Windows「Microsoft YaHei UI」
    property int labelWeight: Font.DemiBold
    // 原因：拼进 label 时它会占 advance 却不一定有字形
    property string indicator: ""
    property bool elideLabel: false
    property bool focusOnClick: true
    signal activated()

    // 外观预览用：把按钮强制拉进 hover 态（没人挪鼠标时四种式样没差别）。
    // 默认 false，对真实交互零影响。
    property bool demoHot: false
    readonly property bool hot: hover.hovered || demoHot
    // 0=描边生长 1=四线描边 2=圆形浸染 3=横扫填充（默认绑外观选择；预览舞台可重绑）。
    property int mode: Shell.appearance.buttonFx
    // 透视板上的按钮（落地页右上动作组）：自己不再画玻璃，脸由 PerspectiveSlab
    // 在投影后的最终位置统一画——按钮里再画一层会和板面折射互相盖掉。
    property bool glass: false

    // 语义尺寸档（页面级统一规则，避免每页写死亡尺寸）
    property string tier: "auto"
    readonly property bool tierHeader: tier === "header" || tier === "icon"
    readonly property bool tierFooter: tier === "footer"
    readonly property bool tierIcon: tier === "icon"
    readonly property int tierHeight: tierIcon || tierHeader ? 30
                                         : tierFooter ? 32
                                         : compact ? Shell.theme.controlHeightSm : Shell.theme.controlHeight
    readonly property int tierPadding: tierIcon ? 0
                                      : tier === "header" || tier === "footer" ? 12
                                      : compact ? 16 : 28
    readonly property int tierRadius: tier === "auto" ? Shell.theme.radiusMd : 7

    readonly property int horizontalPadding: tierPadding
    readonly property int indicatorGap: fxButton.indicator !== "" ? 4 : 0
    implicitWidth: tierIcon ? 30
                 : labelText.implicitWidth + indicatorGap
                   + (indicatorText.visible ? indicatorText.implicitWidth : 0)
                   + horizontalPadding
    implicitHeight: tierHeight
    // 紧凑档：封面格那种贴在图上的小动作，标准高度+28 内边距会把底片撑得比字大两倍。
    property bool compact: false
    radius: tierRadius
    activeFocusOnTab: true
    Accessible.role: Accessible.Button
    Accessible.name: label
    ToolTip.visible: elideLabel && labelText.truncated && hover.hovered
    ToolTip.text: label
    ToolTip.delay: 600
    // 禁用态（Item.enabled）：半透明 + HoverHandler 不活跃。
    opacity: enabled ? 1 : 0.45
    Behavior on opacity {
        enabled: Shell.theme.animationsEnabled
        NumberAnimation { duration: Shell.theme.durationFast }
    }
    color: fxButton.glass ? "transparent"
         : hot ? "transparent" : (mode === 1 || mode === 3 ? Shell.theme.tint
                                                           : Shell.theme.surfaceAlt)
    border.width: activeFocus || pointer.pressed ? 2 : 1
    // 键盘焦点环优先于玻璃亮边（否则 Tab 到动作组看不见落点）。
    border.color: activeFocus ? Shell.theme.focusRing
                  : pointer.pressed ? Shell.theme.accentPressed
                  : fxButton.glass && !!GlassBackdrop.layer ? "#8CFFFFFF"
                  : (hot ? Shell.theme.border : Shell.theme.borderStrong)

    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                || event.key === Qt.Key_Space) {
            fxButton.activated()
            event.accepted = true
        }
    }

    HoverHandler { id: hover }

    component FxLine: Rectangle {
        color: Shell.theme.accent
        Behavior on height {
            enabled: Shell.theme.animationsEnabled
            NumberAnimation {
                duration: 300
                easing { type: Easing.BezierSpline; bezierCurve: [0.25, 0.1, 0.25, 1, 1, 1] }
            }
        }
        Behavior on width {
            enabled: Shell.theme.animationsEnabled
            NumberAnimation {
                duration: 300
                easing { type: Easing.BezierSpline; bezierCurve: [0.25, 0.1, 0.25, 1, 1, 1] }
            }
        }
    }

    // ---- 式样 2：圆形浸染 ----
    Rectangle {
        visible: fxButton.mode === 2
        anchors.fill: parent
        radius: fxButton.radius
        scale: hot ? 1 : 0
        opacity: hot ? 1 : 0
        gradient: Gradient {
            GradientStop { position: 0.0; color: Shell.theme.accent }
            GradientStop { position: 1.0; color: Shell.theme.accentPressed }
        }
        Behavior on scale {
            enabled: Shell.theme.animationsEnabled
            NumberAnimation {
                duration: 300
                easing { type: Easing.BezierSpline; bezierCurve: [0.25, 0.1, 0.25, 1, 1, 1] }
            }
        }
        Behavior on opacity {
            enabled: Shell.theme.animationsEnabled
            NumberAnimation {
                duration: 300
                easing { type: Easing.BezierSpline; bezierCurve: [0.25, 0.1, 0.25, 1, 1, 1] }
            }
        }
    }

    // ---- 式样 3：横扫填充 ----
    Rectangle {
        visible: fxButton.mode === 3
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.right: parent.right
        width: hot ? parent.width : 0
        radius: fxButton.radius
        color: Shell.theme.accent
        Behavior on width {
            enabled: Shell.theme.animationsEnabled
            NumberAnimation {
                duration: 300
                easing { type: Easing.BezierSpline; bezierCurve: [0.25, 0.1, 0.25, 1, 1, 1] }
            }
        }
    }

    // ---- 式样 0 描边生长 / 式样 1 四线描边：共 8 条 2px 线 ----
    // 右上竖
    FxLine {
        visible: fxButton.mode === 0
        anchors.top: parent.top
        anchors.right: parent.right
        width: 2
        height: hot ? parent.height : 0
    }
    // 右上横
    FxLine {
        visible: fxButton.mode === 0
        anchors.top: parent.top
        anchors.right: parent.right
        height: 2
        width: hot ? parent.width : 0
    }
    // 左下竖
    FxLine {
        visible: fxButton.mode === 0
        anchors.bottom: parent.bottom
        anchors.left: parent.left
        width: 2
        height: hot ? parent.height : 0
    }
    // 左下横
    FxLine {
        visible: fxButton.mode === 0
        anchors.bottom: parent.bottom
        anchors.left: parent.left
        width: hot ? parent.width : 0
        height: 2
    }
    // 右下竖
    FxLine {
        visible: fxButton.mode === 1
        anchors.bottom: parent.bottom
        anchors.right: parent.right
        width: 2
        height: hot ? parent.height : 0
    }
    // 右下横
    FxLine {
        visible: fxButton.mode === 1
        anchors.bottom: parent.bottom
        anchors.right: parent.right
        width: hot ? parent.width : 0
        height: 2
    }
    // 左上竖
    FxLine {
        visible: fxButton.mode === 1
        anchors.top: parent.top
        anchors.left: parent.left
        width: 2
        height: hot ? parent.height : 0
    }
    // 左上横
    FxLine {
        visible: fxButton.mode === 1
        anchors.top: parent.top
        anchors.left: parent.left
        width: hot ? parent.width : 0
        height: 2
    }

    // ---- 点击面（2026-10-30）：此前只有 HoverHandler，activated() 从不发出，
    // 设置/开始检查/刷新设备等 52 处 FxButton 全部点不动。放在最后，盖在
    // 装饰层之上；禁用态跟随 enabled。 ----
    MouseArea {
        id: pointer
        anchors.fill: parent
        enabled: fxButton.enabled
        cursorShape: Qt.PointingHandCursor
        onClicked: {
            if (fxButton.focusOnClick) fxButton.forceActiveFocus()
            fxButton.activated()
        }
    }

    // ---- 文字（0/1 式 hover=accentText，2/3 式 hover=onAccent）----
    Row {
        id: labelRow
        anchors.centerIn: parent
        spacing: fxButton.indicatorGap
        Text {
            id: labelText
            width: fxButton.elideLabel
                   ? Math.max(0, fxButton.width - fxButton.horizontalPadding
                              - (indicatorText.visible
                                 ? fxButton.indicatorGap + indicatorText.implicitWidth : 0))
                   : implicitWidth
            horizontalAlignment: Text.AlignHCenter
            elide: fxButton.elideLabel ? Text.ElideRight : Text.ElideNone
            text: fxButton.label
            color: (fxButton.mode === 0 || fxButton.mode === 1)
                       ? (fxButton.hot ? Shell.theme.accentText : Shell.theme.text)
                       : (fxButton.hot ? Shell.theme.onAccent : Shell.theme.text)
            font.pixelSize: Shell.theme.fontCaption
            font.weight: fxButton.labelWeight
        }
        Text {
            id: indicatorText
            visible: fxButton.indicator !== ""
            text: fxButton.indicator
            color: labelText.color
            font.pixelSize: Shell.theme.fontCaption
            // Normal 字重：DemiBold 回退链里 ▾/▴ 可能没有字形（见属性注释）
            font.weight: Font.Normal
        }
    }
}
