import QtQuick
import Vocalis 1.0

Item {
    id: reveal
    default property alias content: body.data
    property bool expanded: false
    property bool animated: true
    property real progress: expanded ? 1 : 0
    // 问题4：childrenRect 晚一拍，展开高度会停在旧值（GSV 调度台「参考音卡」行
    // 被卡片底边拦腰裁掉）。改为显式累加子项 (y+height) 同步求内容底边。
    readonly property real contentBottom: {
        let bottom = 0
        for (let i = 0; i < body.children.length; ++i) {
            const it = body.children[i]
            bottom = Math.max(bottom, it.y + it.height)
        }
        return bottom
    }
    implicitHeight: reveal.contentBottom * progress
    clip: true
    visible: progress > 0
    enabled: expanded

    Behavior on progress {
        NumberAnimation {
            duration: reveal.animated && Shell.theme.animationsEnabled ? 360 : 0
            easing.type: Easing.BezierSpline
            easing.bezierCurve: [0.2, 0.85, 0.25, 1, 1, 1]
        }
    }
    property Item bodyItem: Item {
        id: body
        parent: reveal
        width: reveal.width
        y: -7 * (1 - reveal.progress)
        opacity: reveal.progress
    }
}
