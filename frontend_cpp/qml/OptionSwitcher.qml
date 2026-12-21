// 等分选择器（M4.1-D）：jelly（果冻回弹）/ ink（瞬时切换）两模式。
//
// 规格：components_keep.html .sw + settings_preview.html ap-sw（逐值）：
// - 容器：surface-soft 底、border 1px、radius 10、padding 3；pill 30px 高
//   accent 圆角块 translateX(i*seg)；选中字 on-accent
// - jelly：pill 滑动 380ms cubic-bezier(.34,1.42,.6,1) + 果冻 scaleX
//   1→1.09(134ms)→0.95(151ms)→1(134ms)（420ms，32%/68% 关键点比例切分）
// - ink：pill 瞬移（Behavior.enabled: false）
// 零 JS；外观页预览舞台消费（等分选择器组件化+钉）。
import QtQuick
import Vocalis 1.0

Rectangle {
    id: sw
    property int count: 2
    property int currentIndex: 0
    property var labels: []
    signal activated(int index)
    property int mode: Shell.appearance.optionAnimation  // 0=jelly 1=ink

    implicitWidth: count * 88 + 16
    implicitHeight: 46
    radius: 10
    color: Shell.theme.surfaceAlt
    border.width: 1
    border.color: Shell.theme.border

    // ---- pill（accent 滑块 + 果冻）----
    // 2026-11-04：果冻原来靠一个同色子矩形做 scaleX。子矩形放大时圆角不跟着
    // 变，看起来是 pill 边上鼓出一个方块；而且它溢出容器后压着边框。改成
    // 直接缩 pill 自身——圆角跟着一起缩，边缘始终是圆的。
    // 内边距同时从 3 放到 8：1.09 倍溢出约 4px，留在 padding 里，不顶穿容器。
    Rectangle {
        id: pill
        x: 8 + sw.currentIndex * sw.seg
        y: 8
        width: sw.seg
        height: 30
        radius: 7
        color: Shell.theme.accent
        transformOrigin: Item.Center

        Behavior on x {
            enabled: sw.mode === 0
            ParallelAnimation {
                NumberAnimation {
                    duration: 380
                    easing { type: Easing.BezierSpline; bezierCurve: [0.34, 1.42, 0.6, 1, 1, 1] }
                }
                SequentialAnimation {
                    NumberAnimation {
                        target: pill
                        property: "scale"
                        from: 1
                        to: 1.09
                        duration: 134
                        easing.type: Easing.Linear
                    }
                    NumberAnimation {
                        target: pill
                        property: "scale"
                        from: 1.09
                        to: 0.95
                        duration: 151
                        easing.type: Easing.Linear
                    }
                    NumberAnimation {
                        target: pill
                        property: "scale"
                        from: 0.95
                        to: 1
                        duration: 134
                        easing.type: Easing.Linear
                    }
                }
            }
        }
    }

    readonly property real seg: (width - 16) / count

    // ---- 选项行 ----
    Row {
        anchors.fill: parent
        anchors.margins: 8

        Repeater {
            model: sw.count
            delegate: Item {
                id: opt
                required property int index
                width: sw.seg
                height: 30
                readonly property bool selected: sw.currentIndex === index

                Text {
                    anchors.centerIn: parent
                    text: sw.labels.length > index ? sw.labels[index] : ""
                    color: opt.selected ? Shell.theme.onAccent : Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontCaption
                    font.weight: opt.selected ? Font.Medium : Font.Normal
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: sw.activated(opt.index)
                }
            }
        }
    }
}
