// 分段选择
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: seg
    property var labels: []
    property int currentIndex: 0
    property real segWidth: 104
    property bool interactive: true
    // true = 段宽由容器宽度均分（形式上的『选项组铺满一行』），否则用 segWidth
    property bool stretch: false
    signal activated(int index)

    readonly property int count: labels.length
    implicitWidth: Math.max(1, count) * segWidth + 4
    readonly property real seg: stretch ? Math.max(1, (width - 4) / Math.max(1, count)) : segWidth
    implicitHeight: 30
    radius: Shell.theme.radiusMd
    color: Shell.theme.surface
    border.width: 1
    border.color: Shell.theme.borderStrong
    opacity: interactive ? 1 : 0.45

    Rectangle {
        x: 2 + seg.currentIndex * seg.seg
        y: 2
        width: seg.seg
        height: seg.height - 4
        radius: Shell.theme.radiusSm
        color: Shell.theme.surfaceAlt
        border.width: 1
        border.color: Shell.theme.border
        Behavior on x {
            enabled: Shell.theme.animationsEnabled
            NumberAnimation {
                duration: Shell.theme.durationBase
                easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
            }
        }
    }

    Row {
        anchors.fill: parent
        Repeater {
            model: seg.labels
            delegate: Item {
                id: segItem
                required property int index
                required property string modelData
                width: seg.seg
                height: seg.height

                Text {
                    anchors.centerIn: parent
                    text: segItem.modelData
                    textFormat: Text.PlainText
                    color: segItem.index === seg.currentIndex ? Shell.theme.text : Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    font.weight: segItem.index === seg.currentIndex ? Font.DemiBold : Font.Normal
                }
                MouseArea {
                    anchors.fill: parent
                    enabled: seg.interactive
                    cursorShape: Qt.PointingHandCursor
                    onClicked: seg.activated(segItem.index)
                }
            }
        }
    }
}
