// 状态筛选 chips
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

GridLayout {
    id: bar
    required property var controller
    property string scopeId: ""
    property string movedFilename: ""
    property string movedState: ""
    readonly property bool ready: controller.audioStateCounts.all !== undefined
    function stateName(state) {
        return I18n.text(controller.toolsWorkflow && state === "not_generated"
                         ? "tools.audio_status.not_imported" : "production.audio_status." + state)
    }
    columns: width >= 530 ? 2 : 1
    // chip 间距 8、换行行距 8（原 12 / 2）
    columnSpacing: 8
    rowSpacing: 8
    onScopeIdChanged: movedFilename = ""
    onReadyChanged: if (!ready) movedFilename = ""
    onVisibleChanged: if (!visible) movedFilename = ""

    Connections {
        target: bar.controller
        enabled: bar.visible
        function onAudioFilterTransition(filename, state) {
            bar.movedFilename = filename
            bar.movedState = state
            noticeTimeout.restart()
        }
    }
    Timer {
        id: noticeTimeout
        interval: 5500
        onTriggered: bar.movedFilename = ""
    }

    Flow {
        Layout.fillWidth: true
        // chips 间距 8（原 5），一行放不下允许换行
        spacing: 8
        Repeater {
            model: ["all", "not_generated", "not_exported", "exported"]
            ItemDelegate {
                id: choice
                required property string modelData
                readonly property bool selected: bar.controller.audioFilter === modelData
                readonly property string label: bar.stateName(modelData)
                readonly property string count: bar.ready ? String(bar.controller.audioStateCounts[modelData]) : "—"
                readonly property color dotColor: modelData === "exported" ? Shell.theme.success
                    : modelData === "not_exported" ? Shell.theme.warning
                    : selected ? Shell.theme.accent : Shell.theme.textSecondary
                objectName: "productionAudioFilter:" + modelData
                // 高度 22、左右内边距 11（原 8），全圆角
                implicitHeight: 22
                implicitWidth: buttonLine.implicitWidth + 22
                leftPadding: 11
                rightPadding: 11
                topPadding: 0
                bottomPadding: 0
                hoverEnabled: true
                enabled: bar.ready || modelData === "all"
                focusPolicy: Qt.TabFocus
                Accessible.role: Accessible.RadioButton
                Accessible.name: label + " " + count
                Accessible.checkable: true
                Accessible.checked: selected
                onClicked: {
                    bar.movedFilename = ""
                    bar.controller.setAudioFilter(modelData)
                }
                background: Rectangle {
                    radius: Shell.theme.radiusPill
                    color: choice.selected ? Shell.theme.tint
                         : choice.hovered ? Shell.theme.surfaceAlt : Shell.theme.surface
                    border.color: choice.activeFocus ? Shell.theme.focusRing
                                : choice.selected ? Shell.theme.accent : Shell.theme.border
                }
                contentItem: RowLayout {
                    id: buttonLine
                    spacing: 4
                    // dot 6px；dot-文字间距 6（spacing4 + rightMargin2）
                    Rectangle {
                        implicitWidth: 6
                        implicitHeight: 6
                        radius: 3
                        Layout.rightMargin: 2
                        color: choice.dotColor
                    }
                    Text {
                        text: choice.label
                        color: choice.selected ? Shell.theme.accentText : Shell.theme.text
                        font.pixelSize: 11
                        font.weight: choice.selected ? Font.DemiBold : Font.Normal
                    }
                    // 计数 mono 10，与文字间距 4
                    Text {
                        id: countLabel
                        text: choice.count
                        color: choice.selected ? Shell.theme.accentText : Shell.theme.textSecondary
                        font.pixelSize: 10
                        font.family: "Consolas"
                        font.weight: choice.selected ? Font.DemiBold : Font.Normal
                    }
                }
            }
        }
    }
    Text {
        objectName: "productionAudioFilterNotice"
        Layout.fillWidth: bar.columns === 1
        Layout.preferredWidth: Math.min(280, bar.width * 0.30)
        Layout.preferredHeight: Shell.theme.fontCaption + 5
        Layout.alignment: Qt.AlignVCenter
        opacity: bar.movedFilename !== "" ? 1 : 0
        text: bar.movedFilename !== "" ? I18n.text("production.audio_status.moved").arg(bar.movedFilename)
                                           .arg(bar.stateName(bar.movedState)) : ""
        textFormat: Text.PlainText
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
        ToolTip.visible: opacity > 0 && moveNoticeHover.hovered && truncated
        ToolTip.text: text
        HoverHandler { id: moveNoticeHover }
    }
}
