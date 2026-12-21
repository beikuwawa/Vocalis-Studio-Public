// 实时帧率徽章（M5.1）：FrameMonitor 每 500ms 更新滚动 FPS。
//
// 绿=≥60fps 且无 >20ms 长帧；黄=单次 ~33ms 丢帧（均值可能暂为 59）；
// 红=持续低于 60fps 或更长的长帧。持续下限按 60fps 判。空闲 500ms 后保留最近一次读数并减淡（没有重绘不算掉帧）。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: badge
    objectName: "frameRateBadge"

    readonly property int frameState: Shell.frameRate.state

    implicitHeight: 26
    implicitWidth: badgeRow.implicitWidth + 22
    radius: Shell.theme.radiusPill
    color: Shell.theme.surfaceAlt
    border.width: 1
    border.color: badge.frameState === 3 ? Shell.theme.failureBorder
                : badge.frameState === 2 ? Shell.theme.warning
                : Shell.theme.border
    opacity: Shell.frameRate.active || Shell.frameRate.stallRecent ? 1 : 0.55
    Behavior on opacity {
        NumberAnimation {
            duration: Shell.theme.durationFast
            easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
        }
    }

    RowLayout {
        id: badgeRow
        anchors.centerIn: parent
        spacing: 7
        Rectangle {
            Layout.preferredWidth: 7
            Layout.preferredHeight: 7
            radius: 3.5
            color: badge.frameState === 1 ? Shell.theme.success
                 : badge.frameState === 2 ? Shell.theme.warning
                 : badge.frameState === 3 ? Shell.theme.failure
                 : Shell.theme.textDisabled
        }
        Text {
            text: Shell.frameRate.label
            color: badge.frameState === 3 ? Shell.theme.failure
                 : badge.frameState === 2 ? Shell.theme.warning
                 : Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontMicro
            font.weight: Font.Medium
        }
    }
}
