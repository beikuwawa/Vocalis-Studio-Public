// 下拉三变体（M4.1-D）：自定义下拉（触发器 + Popup 弹层）。
//
// 规格：components_keep.html dd-trigger/dd-menu + apdd 三变体（参数逐值）：
// - 锚定缩放（0）：enter opacity 140ms + scale .96→1 180ms cubic-bezier(.2,0,0,1)
// - 逐项错峰（1 默认）：enter 容器 opacity 160ms + y -8→0 200ms；项 opacity
//   150ms + y -6→0 170ms，delay 40+28i ms（SequentialAnimation 门控实现）
// - 弹簧过冲（2）：enter scaleY .88→1 + y -6→0 260ms cubic-bezier(.34,1.56,.64,1)
//   + opacity 150ms（origin 顶左）
// 触发器 caret 旋转 200ms cubic-bezier(.2,0,0,1)。零 JS；颜色全走主题代币。
//
// 键盘（M5-C）：触发器 activeFocusOnTab → Enter/Space/Down 打开；弹层内
// Up/Down 移动高亮、Enter 选中并关闭、Esc 关闭并把焦点还给触发器。
// 弹层保持 focus: true + CloseOnEscape（i18n_catalog 的静态门会检查）。
import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

Item {
    id: dd
    property string label
    property var model: []
    property int currentIndex: 0
    signal activated(int index)
    property int mode: Shell.appearance.dropdownFx  // 0..2
    //: 键盘高亮行（-1 = 无）；只在弹层打开期间有意义，鼠标悬停不写它
    property int highlightIndex: -1
    // 无障碍：读屏名由调用方给（控件内只有触发器，不知道业务字段名）。
    property string accessibleName: ""
    property bool elideOptions: false
    property bool motionEnabled: Shell.theme.animationsEnabled

    implicitWidth: 200
    implicitHeight: Shell.theme.controlHeight
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45
    ToolTip.visible: triggerHover.hovered && triggerLabel.truncated && !dd.opened
    ToolTip.text: dd.label
    ToolTip.delay: 600

    // 组件内**不写** currentIndex：外部 `currentIndex: <binding>` 的调用方
    //（PageAnnotate/PageInfer/PageTools/SettingsOverlay）靠内部回写会把绑定打断，
    // 之后控制器再更新也不动。选中只发 activated，由持有方回写；
    // 无绑定的独立用法（PageHome 新建面板、外观演示位）在调用点自接 onActivated。
    Accessible.role: Accessible.ComboBox
    Accessible.name: dd.accessibleName
    Accessible.focusable: true

    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                || event.key === Qt.Key_Space || event.key === Qt.Key_Down) {
            dd.opened = true
            dd.highlightIndex = dd.currentIndex  // 打开即从当前项开始走
            menuPopup.open()
            event.accepted = true
        } else if (event.key === Qt.Key_Escape && dd.opened) {
            dd.opened = false
            menuPopup.close()
            event.accepted = true
        }
    }

    // ---- 触发器 ----
    Rectangle {
        id: trigger
        anchors.fill: parent
        radius: Shell.theme.radiusMd
        color: triggerHover.hovered ? Shell.theme.tint : Shell.theme.surfaceAlt
        border.width: dd.activeFocus ? 2 : 1
        border.color: dd.activeFocus ? Shell.theme.focusRing
                                     : (triggerHover.hovered ? Shell.theme.accent
                                                             : Shell.theme.border)

        HoverHandler { id: triggerHover }
        ToolTip.visible: dd.elideOptions && triggerHover.hovered && triggerLabel.truncated
        ToolTip.text: dd.label
        ToolTip.delay: 600
        TapHandler {
            onTapped: {
                dd.forceActiveFocus()
                // 开态再点触发器 = 关闭。closePolicy 配 CloseOnPressOutsideParent：
                // 触发器在弹层父项内，press 不会被「点外关闭」先吞，这里翻转一次
                // 就够（原先 PressOutside 先关、这里再翻回 true，出现「点不灭」）。
                // open()/close() 命令式调用：visible 绑定会被 C++ 写打断，双保险。
                if (dd.opened) {
                    dd.opened = false
                    menuPopup.close()
                } else {
                    dd.highlightIndex = dd.currentIndex
                    dd.opened = true
                    menuPopup.open()
                }
            }
        }

        Row {
            anchors.fill: parent
            anchors.leftMargin: 12
            anchors.rightMargin: 10
            spacing: 8

            Text {
                id: triggerLabel
                width: parent.width - parent.spacing - caretText.width
                text: dd.label
                color: triggerHover.hovered ? Shell.theme.accentText : Shell.theme.text
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.Normal
                elide: Text.ElideRight
                anchors.verticalCenter: parent.verticalCenter
            }

            Text {
                id: caretText
                text: "▾"
                color: triggerHover.hovered ? Shell.theme.accentText : Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                anchors.verticalCenter: parent.verticalCenter
                rotation: dd.opened ? 180 : 0
                Behavior on rotation {
                    enabled: dd.motionEnabled
                    NumberAnimation {
                        duration: 200
                        easing { type: Easing.BezierSpline; bezierCurve: [0.2, 0, 0, 1, 1, 1] }
                    }
                }
            }
        }
    }

    // ---- 弹层 ----
    property bool opened: false
    // 弹层高度上限（2026-11-04）：外观页有 12 项的字段，整列铺开会把窗口顶穿。
    // 34 = 单行高，+10 = 上下 padding。超过 260 就滚动，滚动条按需出现。
    readonly property real menuHeight: Math.min(
        10 + Math.max(1, dd.model && dd.model.length ? dd.model.length : 8) * 34, 260)

    Popup {
        id: menuPopup
        // 真窗走查读弹层真实可见性（dd.opened 与 Popup.visible 会因绑定被打断而分叉）。
        objectName: "comboMenuPopup"
        // 下方放不下就翻到触发器上方：窗口高 760、设置页最后一行在 y≈680，
        // 12 项弹层必然溢出。Window.height 在非 Window 上下文可能取不到（取到 0
        // 会恒判为「放不下」而把弹层推到看不见的地方），所以拿不到就不翻转。
        y: {
            const sceneY = dd.mapToItem(null, 0, 0).y
            const winH = dd.Window && dd.Window.height ? dd.Window.height : 0
            return (winH > 0 && sceneY + dd.height + 6 + dd.menuHeight > winH)
                   ? -dd.menuHeight - 6 : dd.height + 6
        }
        width: dd.width
        // Popup 的高度按 contentItem 的 implicit 尺寸算，ListView 显式 height
        // 不计入——只给 contentItem 设 height 会得到一条 10px 的缝（2026-11-04
        // 实测 popupH=10）。这里把高度钉在 Popup 上。
        height: dd.menuHeight
        padding: 5
        // 触发器的 TapHandler 只翻转 dd.opened；没有这条绑定弹层永远不出现
        //（2026-10-31 真窗走查：caret 旋转但菜单无内容，同 FxButton 无点击面一族）。
        visible: dd.opened
        // Esc 关闭要求弹层持有活动焦点（QQuickPopup::keyPressEvent 首行早退）。
        focus: true
        // PressOutsideParent：点父项（触发器）不触发「点外关闭」，交给触发器
        // 自己的 TapHandler 翻转；点页面其余处照常关。
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
        onAboutToHide: dd.opened = false
        onOpened: dd.opened = true

        background: Rectangle {
            radius: 11
            color: Shell.theme.surface
            border.width: 1
            border.color: Shell.theme.border
            // 弹层投影（分层矩形近似；溢出 background 边界可见，无 layer）。
            Rectangle {
                x: -3
                y: 3
                width: parent.width + 6
                height: parent.height + 6
                radius: 13
                color: Shell.theme.shadowColor
                opacity: 0.10
            }
        }

        // 用 ListView 而不是 Column + Repeater：外观页有 12 项的字段，
        // 全铺开会顶穿窗口；限高 + 按需滚动才站得住。键盘逻辑原样挂在
        // contentItem 上（Popup focus: true 把焦点交给这棵树）。
        contentItem: ListView {
            width: menuPopup.availableWidth
            height: dd.menuHeight - 10
            clip: true
            focus: true
            model: dd.model
            ScrollBar.vertical: VScrollBar { }

            Keys.onPressed: function(event) {
                if (event.key === Qt.Key_Up) {
                    dd.highlightIndex = Math.max(0, dd.highlightIndex - 1)
                    event.accepted = true
                } else if (event.key === Qt.Key_Down) {
                    dd.highlightIndex = Math.min(dd.model.length - 1,
                                                 dd.highlightIndex + 1)
                    event.accepted = true
                } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                    var index = dd.highlightIndex
                    if (index >= 0 && index < dd.model.length) {
                        dd.activated(index)  // 不写 currentIndex（保外部绑定）
                    }
                    dd.opened = false
                    menuPopup.close()
                    dd.forceActiveFocus()  // 选中后焦点回到触发器，继续可键盘操作
                    event.accepted = true
                } else if (event.key === Qt.Key_Escape) {
                    dd.opened = false
                    menuPopup.close()
                    dd.forceActiveFocus()  // Esc 关闭后焦点还给触发器
                    event.accepted = true
                }
            }

            delegate: ItemDelegate {
                id: optItem
                required property int index
                required property string modelData
                width: ListView.view ? ListView.view.width : 0
                height: 34
                rightPadding: dd.elideOptions ? 32 : padding
                ToolTip.visible: dd.elideOptions && hovered && optionLabel.truncated
                ToolTip.text: optItem.modelData
                ToolTip.delay: 600

                // 逐项错峰（mode 1）：optShow 由 SequentialAnimation 驱动
                // （打开瞬间 from:0 重置 + Pause 40+28i 错峰 + 150ms 落位）。
                opacity: dd.motionEnabled && dd.mode === 1 ? optItem.optShow : 1

                property real optShow: 0
                SequentialAnimation {
                    running: dd.motionEnabled && menuPopup.visible && dd.mode === 1
                    PauseAnimation { duration: 40 + optItem.index * 28 }
                    NumberAnimation {
                        target: optItem
                        property: "optShow"
                        from: 0
                        to: 1
                        duration: 150
                        easing.type: Easing.Linear
                    }
                }
                transform: Translate {
                    y: dd.motionEnabled && dd.mode === 1 ? (1 - optItem.optShow) * -6 : 0
                }

                background: Rectangle {
                    radius: 8
                    color: dd.currentIndex === index
                           || dd.highlightIndex === index || hovered
                               ? Shell.theme.tint : "transparent"
                    Text {
                        visible: dd.currentIndex === index
                        anchors.right: parent.right
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        text: "✓"
                        color: Shell.theme.accentText
                        font.pixelSize: Shell.theme.fontMicro
                    }
                }
                contentItem: Text {
                    id: optionLabel
                    text: optItem.modelData
                    elide: dd.elideOptions ? Text.ElideRight : Text.ElideNone
                    color: optItem.hovered || dd.currentIndex === optItem.index
                           || dd.highlightIndex === optItem.index
                               ? Shell.theme.accentText : Shell.theme.text
                    font.pixelSize: Shell.theme.fontBody
                    verticalAlignment: Text.AlignVCenter
                }

                onClicked: {
                    dd.activated(optItem.index)  // 不写 currentIndex（保外部绑定）
                    dd.highlightIndex = optItem.index
                    dd.opened = false
                    menuPopup.close()
                }
            }
        }

        // ---- 弹层整体进入动画（三变体各自参数）----
        enter: Transition {
            enabled: dd.motionEnabled
            ParallelAnimation {
                NumberAnimation {
                    property: "opacity"
                    from: 0
                    to: 1
                    duration: dd.mode === 0 ? 140 : 150
                }
                NumberAnimation {
                    property: "scale"
                    from: dd.mode === 2 ? 0.88 : 0.96
                    to: 1
                    duration: dd.mode === 0 ? 180 : (dd.mode === 1 ? 200 : 260)
                    easing {
                        type: Easing.BezierSpline
                        bezierCurve: dd.mode === 2 ? [0.34, 1.56, 0.64, 1, 1, 1]
                                                    : [0.2, 0, 0, 1, 1, 1]
                    }
                }
                NumberAnimation {
                    property: "y"
                    from: dd.mode === 1 ? (dd.height + 6) - 8 : (dd.height + 6) - 6
                    to: dd.height + 6
                    duration: dd.mode === 1 ? 200 : 260
                    easing {
                        type: Easing.BezierSpline
                        bezierCurve: dd.mode === 2 ? [0.34, 1.56, 0.64, 1, 1, 1]
                                                    : [0.2, 0, 0, 1, 1, 1]
                    }
                }
            }
        }
    }
}
