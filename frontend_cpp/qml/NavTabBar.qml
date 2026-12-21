// 主页签栏（M4.1-D）：三模式指示器（elastic/sweep/ripple）。
//
// 规格：settings_preview.html ap-tabs——tab 高 44、等宽 108px、选中字
// accent-text 粗体；指示器 3px accent 全 tab 宽：
// - elastic（默认）：指示器滑动 260ms cubic-bezier(.34,1.3,.64,1)
// - sweep：指示器瞬移（Behavior.enabled: false）
// - ripple：滑动 200ms cubic-bezier(.23,1,.32,1) + 选中 tab 波纹扩散 520ms
//   （accent 圆 scale .18→3 + 淡出；tab 容器 clip——仅 3 个主页签，非列表委托）
// 零 JS：常量三元 + 算术绑定；波纹 running 绑定选中变化（选中即播一次）。
import QtQuick
import Vocalis 1.0

Rectangle {
    id: bar
    signal triggered(int index)

    implicitWidth: Shell.pageLabels.length * 108
    implicitHeight: 44
    color: Shell.theme.surface

    readonly property int tabCount: Shell.pageLabels.length
    readonly property int tabWidth: 108
    property int mode: Shell.appearance.mainTab
    property int selectedIndex: 0

    // ---- 指示器 ----
    Rectangle {
        id: indicator
        x: bar.selectedIndex * bar.tabWidth
        y: parent.height - 3
        width: bar.tabWidth
        height: 3
        radius: 1.5
        color: Shell.theme.accent
        Behavior on x {
            enabled: bar.mode !== 1
            NumberAnimation {
                duration: bar.mode === 2 ? 200 : 260
                easing {
                    type: Easing.BezierSpline
                    bezierCurve: bar.mode === 2 ? [0.23, 1, 0.32, 1, 1, 1]
                                                : [0.34, 1.3, 0.64, 1, 1, 1]
                }
            }
        }
    }

    // ---- 页签行（文案来自 Shell.pageLabels，QStringList）----
    Row {
        id: tabRow
        anchors.fill: parent

        Repeater {
            model: Shell.pageLabels
            delegate: Item {
                id: tab
                required property int index
                required property string modelData
                x: index * bar.tabWidth
                width: bar.tabWidth
                height: bar.height
                readonly property bool selected: bar.selectedIndex === index

                // 波纹层：ripple 模式下选中 tab 扩散一次（选中变化 false→true 启动）。
                Item {
                    anchors.fill: parent
                    clip: true
                    visible: bar.mode === 2
                    Rectangle {
                        id: rippleDot
                        anchors.centerIn: parent
                        width: 46
                        height: 46
                        radius: 23
                        color: Shell.theme.accent
                        opacity: 0
                        scale: 0
                        SequentialAnimation {
                            running: bar.mode === 2 && tab.selected
                            ParallelAnimation {
                                NumberAnimation {
                                    target: rippleDot
                                    property: "scale"
                                    from: 0.18
                                    to: 3
                                    duration: 520
                                    easing.type: Easing.OutQuad
                                }
                                NumberAnimation {
                                    target: rippleDot
                                    property: "opacity"
                                    from: 0.5
                                    to: 0
                                    duration: 520
                                    easing.type: Easing.OutQuad
                                }
                            }
                        }
                    }
                }

                Text {
                    anchors.centerIn: parent
                    text: tab.modelData
                    color: tab.selected ? Shell.theme.accentText : Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontBody
                    font.weight: tab.selected ? Font.DemiBold : Font.Normal
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: bar.triggered(tab.index)
                }
            }
        }
    }
}
