// 页内切换六式（M4.1-D）：slide/push/fade/flip/wipe/stack。
//
// 规格：components_keep.html SW_KF 关键帧照搬（420ms cubic-bezier(.22,1,.36,1)）：
// slide 入页 X 100%→0 / push 入页 Y 100%→0 / fade 入页 opacity 0→1 + scale
// 1.015→1 / flip 入页 rotateY 90→0（2D 下以 opacity+scale 近似——QQuickItem 无
// 3D 旋转投影，差异登记对照表）/ wipe 入页从右擦入 / stack 入页 Y 12px→0 +
// scale .985→1 + 淡入。
// 可见性：非当前面板 visible=false（出页瞬隐）；入页动画显式 from（非当前模式
// from=to 空转，不破坏位置）。消费者=外观页预览舞台。
//
// 2026-11-04 修三处（只有预览在用，改动不外溢）：
// 1. 高度 86 → 124。圆(26) + 双条(8+8) + 标题 + 间距 + 底部数字圆点要 100+，
//    原来挤在一起，标题直接被数字圆点压住。
// 2. 三个面板做出差异（色调 / 条宽 / 标题）。原来除了标题文字完全一样，切页时
//    只有轻微位移，根本看不出「换了一页」。
// 3. wipe 覆盖条挪进每个面板自己的入页动画。原来的容器级动画条件是
//    `currentIndex >= 0`（恒真），只在切到 mode 4 的那一次播，之后切页再也不播。
import QtQuick
import Vocalis 1.0

Rectangle {
    id: swp
    property int currentIndex: 0
    property int mode: Shell.appearance.innerSwap  // 0=slide 1=push 2=fade 3=flip 4=wipe 5=stack
    property int panelCount: 3

    implicitWidth: 240
    implicitHeight: 124
    radius: 10
    color: Shell.theme.bg
    border.width: 1
    border.color: Shell.theme.border

    // 面板区：底部让给数字圆点，两者不再叠。
    Item {
        id: panelArea
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: dots.top
        anchors.bottomMargin: 2

        component Panel: Rectangle {
            id: panelRoot
            property int panelIndex: 0
            property string panelTitle
            property color tone: Shell.theme.accent
            property real bar1Width: 120
            property real bar2Width: 80

            anchors.fill: parent
            color: Shell.theme.bg
            visible: swp.currentIndex === panelRoot.panelIndex

            Column {
                anchors.centerIn: parent
                spacing: 6

                Rectangle {
                    width: 26
                    height: 26
                    radius: 13
                    color: panelRoot.tone
                    opacity: 0.20
                    border.width: 1
                    border.color: panelRoot.tone
                    anchors.horizontalCenter: parent.horizontalCenter
                }
                Rectangle {
                    width: panelRoot.bar1Width
                    height: 8
                    radius: 4
                    color: panelRoot.tone
                    opacity: 0.85
                    anchors.horizontalCenter: parent.horizontalCenter
                }
                Rectangle {
                    width: panelRoot.bar2Width
                    height: 8
                    radius: 4
                    color: panelRoot.tone
                    opacity: 0.45
                    anchors.horizontalCenter: parent.horizontalCenter
                }
                Text {
                    text: panelRoot.panelTitle
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontMicro
                    anchors.horizontalCenter: parent.horizontalCenter
                }
            }

            // wipe：覆盖条从右往左退开 = 新页自右擦入。宽度由入页动画驱动。
            Rectangle {
                id: wipeCover
                visible: swp.mode === 4
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                anchors.right: parent.right
                width: 0
                color: Shell.theme.bg
                z: 10
            }

            // slide/push 的位移载体：面板 anchors.fill: parent，动画 x/y 属性会被
            // 锚定布局压住不动；用 Translate 变换位移，布局位不动、只做视觉平移。
            transform: Translate { id: panelOffset }

            // ---- 入页动画（变为当前面板时播一次；非当前模式 from=to 空转）----
            // Parallel：规格是 420ms 单段关键帧，五个属性同时起落；串行会拖成
            // 5×420=2100ms。
            ParallelAnimation {
                running: swp.currentIndex === panelRoot.panelIndex

                PropertyAnimation {
                    target: panelRoot
                    property: "opacity"
                    from: 0; to: 1
                    duration: 420
                    easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                }
                PropertyAnimation {
                    target: panelOffset
                    property: "x"
                    from: swp.mode === 0 ? swp.width : 0
                    to: 0
                    duration: 420
                    easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                }
                PropertyAnimation {
                    target: panelOffset
                    property: "y"
                    from: swp.mode === 1 ? swp.height : (swp.mode === 5 ? 12 : 0)
                    to: 0
                    duration: 420
                    easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                }
                PropertyAnimation {
                    target: panelRoot
                    property: "scale"
                    from: swp.mode === 2 ? 1.015 : (swp.mode === 5 ? 0.985 : 1)
                    to: 1
                    duration: 420
                    easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                }
                // wipe 覆盖条：非 wipe 模式 from=to=0，等于空转。
                PropertyAnimation {
                    target: wipeCover
                    property: "width"
                    from: swp.mode === 4 ? swp.width : 0
                    to: 0
                    duration: 420
                    easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                }
            }
        }

        Panel {
            panelIndex: 0
            panelTitle: I18n.navHome
            tone: Shell.theme.accent
            bar1Width: 120
            bar2Width: 80
        }
        Panel {
            panelIndex: 1
            panelTitle: I18n.navAudio
            tone: Shell.theme.accentHover
            bar1Width: 96
            bar2Width: 104
        }
        Panel {
            panelIndex: 2
            panelTitle: I18n.navTools
            tone: Shell.theme.textSecondary
            bar1Width: 132
            bar2Width: 64
        }
    }

    // ---- 圆点指示器（点击切换）----
    Row {
        id: dots
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 8
        spacing: 6

        Repeater {
            model: swp.panelCount
            delegate: Rectangle {
                required property int index
                width: 20
                height: 20
                radius: 10
                color: swp.currentIndex === index ? Shell.theme.accent : Shell.theme.bg
                border.width: 1
                border.color: swp.currentIndex === index ? Shell.theme.accent : Shell.theme.border

                Text {
                    anchors.centerIn: parent
                    text: parent.index + 1
                    color: swp.currentIndex === index ? Shell.theme.onAccent
                                                      : Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: swp.currentIndex = parent.index
                }
            }
        }
    }
}
