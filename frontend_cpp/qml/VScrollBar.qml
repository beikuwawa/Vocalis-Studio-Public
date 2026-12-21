// 覆盖式竖向滚动条（M5-c）：thumb-only、按需出现、无轨道/无箭头/无横向。
//
// 规格：trainflow GUIDE §8.2（内嵌宽 8 圆角 4 min-height 24；页面宽 10 圆角 5
// min-height 32；AsNeeded；横向 AlwaysOff）+ JSON scrollbar/scrollbarHover 令牌
// （QSS 硬编码 #B9C0CB 与令牌 #d4d8df 的差取令牌口径，随 5 套主题适配——登记
// docs/frontend_m5_trainflow.md 对照表）。零 JS：常量三元 + 算术绑定。
import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

ScrollBar {
    id: bar
    // compact=true = 卡片/面板内嵌滚动区（宽 8 圆角 4 min-height 24）；
    // 默认 = 页面级（宽 10 圆角 5 min-height 32）。
    property bool compact: false

    implicitWidth: bar.compact ? 8 : 10
    // visible 保持 Qt Basic 样式默认（policy=AsNeeded → true）；自己绑定常量会把
    // 滚动条永久藏掉，只剩下面 contentItem 的 opacity 淡出。
    // minimumSize 是比例（0..1）：min-height 24/32 px 折算比例，height≤0 时取 0。
    minimumSize: bar.height > 0 ? (bar.compact ? 24 / bar.height : 32 / bar.height)
                                : 0
    orientation: Qt.Vertical
    background: Item {}  // thumb-only：无轨道、无箭头（GUIDE §8.2 禁令）。

    contentItem: Rectangle {
        implicitWidth: bar.width
        radius: bar.compact ? 4 : 5
        color: bar.pressed || bar.hovered ? Shell.theme.scrollbarHover
                                          : Shell.theme.scrollbar
        // 按需出现：滚动/悬停期间 active，其余时刻淡出（AsNeeded 由 policy 默认）。
        opacity: bar.active ? 1.0 : 0.0
        Behavior on opacity {
            NumberAnimation {
                duration: Shell.theme.durationFast
                easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
            }
        }
    }
}
