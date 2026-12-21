// 列表卡（M3 共享组件 → M4.1-D 玻璃悬停 → M5-c 平面阴影卡）。
//
// 规格：trainflow GUIDE §7.1 —— 0px 边框 + 阴影（blur 28 / offset (0,6) /
// rgba(28,36,50,28)，QML 等效 = 分层低透明矩形，禁 MultiEffect/layer，登记差异）；
// hover 上浮 y-2（style.hover_lift）；不可用态安静化（§10.17.10 欠账：V 徽标
// 不再用 danger 红，转 textSecondary 系）。选中态保留 2px accent 描边例外
//（规格流水线选中卡「浅暖描边」同款逻辑）。
// 反例纪律（调研 P0-4 / §2.1）：delegate 内禁 clip、layer.enabled、MultiEffect
// ——分层矩形近似（普通节点，无离屏层），普通节点进不透明批次不破批处理。
// 变体用 State 成套切换，不用 Binding 元素。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: card
    property string title
    property string secondary
    property bool secondaryIsError: false
    property bool available: true
    property bool selected: false
    // 行内动作（M5-A 最近项目：恢复 / 移除 / 删除）。空串 = 无动作。
    property string actionLabel: ""
    property string actionObjectName: ""
    signal activated()
    signal actionTriggered()

    implicitHeight: 64
    radius: Shell.theme.radiusLg
    // delegate 纪律禁离屏层（见文件头注释），列表行不做真玻璃：半透明面近似，
    // 让下方装饰背景透出一点点，滚动时仍走普通节点批处理。
    color: Qt.rgba(Shell.theme.surface.r, Shell.theme.surface.g,
                   Shell.theme.surface.b, 0.90)
    border.width: 0
    activeFocusOnTab: true

    Keys.onPressed: function(event) {
        if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                || event.key === Qt.Key_Space) && card.available) {
            card.activated()
            event.accepted = true
        }
    }

    Rectangle {
        anchors.fill: parent
        radius: card.radius
        color: "transparent"
        border.width: 2
        border.color: Shell.theme.focusRing
        visible: card.activeFocus
        z: 2
    }

    HoverHandler { id: hover }

    // 阴影分层（对齐远端 main aadaaa0 实测：卡边峰值暗化 ~8%、约 7px 单调衰减；
    // 与 CardShadow 同一组数值）：3 层偏下矩形，层层外扩 + 下移；shadowColor 是
    // 不透明 RGB 令牌，强度只由下面的 opacity 控制——不要在令牌里再带 alpha，
    // 否则两处相乘会淡到看不见。
    // anchors.fill 的 margin 负值=向该方向外扩：bottomMargin 也必须为负，
    // 写成正数会把阴影底边收进卡片里（下方漏光、只剩上缘发暗）。
    readonly property color shadowTint: Shell.theme.shadowColor
    Rectangle {
        z: -1
        anchors.fill: parent
        anchors.leftMargin: -2
        anchors.rightMargin: -2
        anchors.topMargin: -1
        anchors.bottomMargin: -4
        radius: card.radius + 1
        color: card.shadowTint
        opacity: card.available ? 0.030 : 0.012
        Behavior on opacity {
            NumberAnimation {
                duration: Shell.theme.durationFast
                easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
            }
        }
    }
    Rectangle {
        z: -1
        anchors.fill: parent
        anchors.leftMargin: -4
        anchors.rightMargin: -4
        anchors.topMargin: -2
        anchors.bottomMargin: -8
        radius: card.radius + 3
        color: card.shadowTint
        opacity: card.available ? 0.020 : 0.008
        Behavior on opacity {
            NumberAnimation {
                duration: Shell.theme.durationFast
                easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
            }
        }
    }
    Rectangle {
        z: -1
        anchors.fill: parent
        anchors.leftMargin: -7
        anchors.rightMargin: -7
        anchors.topMargin: -3
        anchors.bottomMargin: -12
        radius: card.radius + 5
        color: card.shadowTint
        opacity: card.available ? 0.012 : 0.005
        Behavior on opacity {
            NumberAnimation {
                duration: Shell.theme.durationFast
                easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
            }
        }
    }

    // hover 上浮 -2px：delegate 根的 y 由 ListView 布局持有，直接写 y 会与
    // 布局抢位（回到布局瞬间跳变）；改用 Translate 做纯视觉位移。
    transform: Translate {
        id: hoverLift
        y: 0
        Behavior on y {
            NumberAnimation {
                duration: 200
                easing { type: Easing.BezierSpline; bezierCurve: [0.23, 1, 0.32, 1, 1, 1] }
            }
        }
    }

    states: [
        State {
            name: "hovered"
            when: hover.hovered && card.available
            // 分组式 PropertyChanges（qmllint: property-changes-parsed）：不写
            // target:，直接以「对象.属性」短语绑定，qmllint 能静态解析。
            PropertyChanges {
                card.color: Shell.theme.hover
                hoverLift.y: -2
            }
        },
        State {
            name: "selected"
            when: card.selected
            PropertyChanges {
                card.color: Shell.theme.tint
                card.border.width: 2
                card.border.color: Shell.theme.accent
            }
        },
        State {
            name: "unavailable"
            when: !card.available
            PropertyChanges {
                dot.color: Shell.theme.surfaceAlt
                dot.border.color: Shell.theme.borderStrong
                dotText.color: Shell.theme.textSecondary
            }
        }
    ]

    transitions: Transition {
        ColorAnimation {
            duration: Shell.theme.durationFast
            easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
        }
        // hover 上浮的位移动画在 hoverLift（Translate）的 Behavior 上，
        // 这里不再对 y 做 Transition（y 已交回布局持有）。
    }

    // 点击面在内容之下：文字不接鼠标，事件仍落到整卡；行内动作按钮在内容层，
    // 因此它的点击不会被整卡吞掉（反过来声明会连按钮一起盖住）。
    MouseArea {
        anchors.fill: parent
        // 不可用条目不可点：空音频槽位点开只会得到一条错误；最近项目行的
        // 不可用原因已写在副标题里，再点也没有新信息。
        enabled: card.available
        cursorShape: card.available ? Qt.PointingHandCursor : Qt.ArrowCursor
        onClicked: {
            card.forceActiveFocus()
            card.activated()
        }
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 16
        anchors.rightMargin: 16
        spacing: 12

        Rectangle {
            id: dot
            // Layout 管理的子项禁止直接写 width/height（qmllint: layout-positioning
            // = 文档明说的 undefined behavior），一律走 Layout.preferred*。
            Layout.preferredWidth: 30
            Layout.preferredHeight: 30
            radius: Shell.theme.radiusMd
            color: Shell.theme.stageChip
            border.width: 1
            border.color: Shell.theme.borderStrong
            Text {
                id: dotText
                anchors.centerIn: parent
                text: "V"
                color: Shell.theme.accent
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.DemiBold
            }
        }

        ColumnLayout {
            spacing: 2
            Layout.fillWidth: true
            Text {
                text: card.title
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.DemiBold
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Text {
                text: card.secondary
                color: card.secondaryIsError ? Shell.theme.failure : Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                elide: Text.ElideMiddle
                Layout.fillWidth: true
            }
        }

        FxButton {
            visible: card.actionLabel !== ""
            objectName: card.actionObjectName
            label: card.actionLabel
            onActivated: card.actionTriggered()
        }
    }
}
