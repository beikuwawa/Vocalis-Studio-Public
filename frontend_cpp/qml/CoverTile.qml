// 封面格（最近项目网格）：视频平台式——封面是主角，下面只留一行项目名。
//
// 为什么不用 ListCard：那一版一行一条，把「空战 · zh」这类元数据摊开写，
// 在透视板上占高且读不出「项目长什么样」。封面格把同一件事压成一张图 + 一个名字。
// 角是直角：delegate 纪律禁 clip/layer/Mask（见 ListCard 文件头），圆角遮不住
// Image 的方角，与其留一圈戳出来的尖，不如整格都直角——媒体缩略图本来就这样。
// 管理动作（换封面 / 删除 / 移除 / 恢复）只在悬停时出现，收在封面右上角一块底片里。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: tile
    property string title
    property url coverSource
    property bool available: true
    property string actionLabel: ""
    // 「换封面」：项目已存在也能改，不是一次性设定。
    property string coverActionLabel: ""
    // 「恢复默认」：删掉项目内那张，回到随包默认图。
    property string resetActionLabel: ""
    // 没上传封面时的兜底图（随包资源，由调用方给，本组件不认具体路径）。
    property url defaultCoverSource
    signal activated()
    signal actionTriggered()
    signal coverActionTriggered()
    signal resetActionTriggered()

    readonly property bool hasOwnCover: coverSource.toString() !== ""
    readonly property real coverHeight: Math.round(width * 9 / 16)

    implicitWidth: 240
    implicitHeight: coverHeight + 24
    activeFocusOnTab: true

    HoverHandler { id: hover }

    // 点击面在封面之下：封面里的动作按钮后声明、压在它上面，所以点动作不会被
    // 整格吞掉（反过来把 MouseArea 放最后会连按钮一起盖住——同 ListCard）。
    MouseArea {
        anchors.fill: parent
        enabled: tile.available
        cursorShape: tile.available ? Qt.PointingHandCursor : Qt.ArrowCursor
        onClicked: {
            tile.forceActiveFocus()
            tile.activated()
        }
    }

    Rectangle {
        id: cover
        width: tile.width
        height: tile.coverHeight
        radius: 0
        color: Shell.theme.surfaceAlt
        border.width: 0

        Image {
            id: art
            anchors.fill: parent
            source: tile.hasOwnCover ? tile.coverSource : tile.defaultCoverSource
            fillMode: Image.PreserveAspectCrop
            // 必须显式异步：Image.asynchronous 官方默认 false，一屏 8 张封面会在
            // GUI 线程里逐个解码（AGENTS.md：解码不得阻塞界面）。
            asynchronous: true
        }

        // 图没到位（读不到/损坏）才露品牌徽标，不留一块死白。
        Text {
            anchors.centerIn: parent
            visible: art.status !== Image.Ready
            text: "V"
            color: Shell.theme.accent
            font.pixelSize: Shell.theme.fontSubtitle
            font.weight: Font.DemiBold
        }

        // 悬停压暗：让右上角的动作在任意封面上都读得清（不悬停时完全不参与绘制）。
        Rectangle {
            anchors.fill: parent
            color: Shell.theme.shadowColor
            opacity: hover.hovered ? 0.26 : 0.0
            Behavior on opacity {
                NumberAnimation {
                    duration: Shell.theme.durationFast
                    easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
                }
            }
        }

        // 动作底：FxButton 在悬停时把自己的面清空（mode 0/1 的「transparent」），
        // 浮在照片上就只剩两个字。这里垫一张不透明小片，文字才有稳定对比度。
        // 底片只比按钮大一圈（4px），按钮走 compact 档——之前用标准档 + 8px 边距，
        // 底片撑到快赶上封面高度的三分之一，用户直接指出「选项太大了」。
        Rectangle {
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: 4
            width: tileActions.implicitWidth + 8
            height: tileActions.implicitHeight + 8
            radius: Shell.theme.radiusSm
            visible: tileActions.visible
            color: Shell.theme.surface
        }

        // 必须锚在封面右上角、并且由这块底片包住：写成 centerIn: parent 会锚到
        // 封面本身，动作组就跑到封面中间去了（2026-11-04 走查实测踩过）。
        RowLayout {
            id: tileActions
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: 8
            spacing: 4
            visible: hover.hovered && (tile.actionLabel !== "" || tile.coverActionLabel !== "")

            FxButton {
                visible: tile.coverActionLabel !== ""
                compact: true
                label: tile.coverActionLabel
                onActivated: tile.coverActionTriggered()
            }
            // 「恢复默认」只在项目自己带封面时出现：没带的人本来就看着默认图。
            FxButton {
                visible: tile.hasOwnCover && tile.resetActionLabel !== ""
                compact: true
                label: tile.resetActionLabel
                onActivated: tile.resetActionTriggered()
            }
            FxButton {
                visible: tile.actionLabel !== ""
                compact: true
                label: tile.actionLabel
                onActivated: tile.actionTriggered()
            }
        }

        Rectangle {
            anchors.fill: parent
            color: "transparent"
            border.width: tile.activeFocus ? 2 : 0
            border.color: Shell.theme.focusRing
            visible: tile.activeFocus
        }
    }

    Text {
        anchors.top: cover.bottom
        anchors.topMargin: 4
        anchors.left: parent.left
        anchors.right: parent.right
        text: tile.title
        color: tile.available ? Shell.theme.text : Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
        elide: Text.ElideRight
    }

    Keys.onPressed: function(event) {
        if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                || event.key === Qt.Key_Space) && tile.available) {
            tile.activated()
            event.accepted = true
        }
    }
}
