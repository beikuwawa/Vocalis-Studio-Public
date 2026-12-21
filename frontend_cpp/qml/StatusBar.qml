// 失败提示保留为低调的一行文字（hover tooltip 看全文），不再出现第二个大胶囊
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: bar
    property var confirmHome: () => true
    Layout.fillWidth: true
    implicitHeight: 36
    color: Shell.theme.surface

    // 统一「·」间隔：两侧各一空格；合并重复空格
    function normalizeSeparators(value) {
        return String(value).replace(/\s*·\s*/g, " · ").replace(/ {2,}/g, " ")
    }

    component MiniTextButton: Item {
        id: mini
        property string label: ""
        signal activated()
        implicitWidth: miniText.implicitWidth + 8
        implicitHeight: 24
        opacity: enabled ? 1 : 0.45
        Text {
            id: miniText
            anchors.centerIn: parent
            text: mini.label
            textFormat: Text.PlainText
            color: miniHover.hovered ? Shell.theme.accent : Shell.theme.textSecondary
            font.pixelSize: 11
        }
        HoverHandler { id: miniHover }
        TapHandler { onTapped: if (mini.enabled) mini.activated() }
    }

    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: 1
        color: Shell.theme.border
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 18
        anchors.rightMargin: 18
        spacing: 16

        // 状态胶囊：高 22 / dot 6 / 内距 9 / 11px。已连接=绿点；有活动任务=tint 底 + 橙
        Rectangle {
            readonly property bool working: Shell.hasActiveWork
            Layout.alignment: Qt.AlignVCenter
            implicitHeight: 22
            implicitWidth: statusPill.implicitWidth + 18
            radius: Shell.theme.radiusPill
            color: working ? Shell.theme.tint : Shell.theme.surface
            border.width: 1
            border.color: working
                          ? Qt.tint("#ffffff", Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                                                       Shell.theme.accent.b, 0.30))
                          : Shell.theme.border
            RowLayout {
                id: statusPill
                anchors.centerIn: parent
                spacing: 6
                Rectangle {
                    Layout.preferredWidth: 6
                    Layout.preferredHeight: 6
                    radius: 3
                    color: parent.parent.working ? Shell.theme.accent
                                                  : (Shell.statusOk ? Shell.theme.success
                                                                    : Shell.theme.failure)
                }
                Text {
                    text: statusPill.parent.working ? qsTr("任务中") : Shell.statusLabel
                    textFormat: Text.PlainText
                    color: statusPill.parent.working ? Shell.theme.accentText : Shell.theme.textSecondary
                    font.pixelSize: 11
                }
            }
        }

        // 当前任务：真实活动任务摘要；无任务时显示「无」
        Text {
            objectName: "statusTaskText"
            Layout.alignment: Qt.AlignVCenter
            Layout.maximumWidth: 420
            elide: Text.ElideRight
            text: qsTr("当前任务：%1").arg(normalizeSeparators(Shell.hasActiveWork
                                                              ? Shell.activeWorkSummary
                                                              : qsTr("无")))
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.pixelSize: 11
            ToolTip.visible: taskHover.hovered && Shell.hasActiveWork
            ToolTip.text: normalizeSeparators(Shell.activeWorkSummary)
            HoverHandler { id: taskHover }
        }

        // 失败提示（低调一行文字；完整内容走 tooltip，不占第二条胶囊高度）
        Text {
            objectName: "workspaceErrorHint"
            readonly property bool shown: Shell.workspaceTabsVisible && Shell.workspaceError !== ""
            visible: shown
            Layout.alignment: Qt.AlignVCenter
            Layout.maximumWidth: 380
            text: Shell.workspaceError
            textFormat: Text.PlainText
            color: Shell.theme.failure
            font.pixelSize: 11
            elide: Text.ElideRight
            ToolTip.visible: errorHover.hovered && shown
            ToolTip.text: Shell.workspaceError
            HoverHandler { id: errorHover }
        }

        // 制作页页脚补充上下文
        Text {
            objectName: "statusPageContext"
            Layout.alignment: Qt.AlignVCenter
            Layout.maximumWidth: 300
            visible: text !== ""
            elide: Text.ElideRight
            color: Shell.theme.textDisabled
            font.pixelSize: 11
            text: {
                if (Shell.page !== 6 && Shell.page !== 8) return ""
                const ctl = Shell.page === 8 ? Shell.air : Shell.land
                if (!ctl || !ctl.loaded) return ""
                const parts = []
                parts.push(I18n.text(Shell.client.openedCategory === "land" ? "category.land" : "category.air"))
                if (ctl.language) parts.push(I18n.text("air.language." + ctl.language))
                let head = parts.join(" · ")
                if (ctl.pageLabel) head += "：" + ctl.pageLabel
                return normalizeSeparators(head)
            }
        }

        Item { Layout.fillWidth: true }

        // 首页文字入口（原大按钮收成 .btn-mini；走查脚本仍按 objectName 点击）
        MiniTextButton {
            objectName: "homeBackButton"
            Layout.alignment: Qt.AlignVCenter
            visible: Shell.page !== 0
            enabled: Shell.page !== 0
            label: I18n.language !== "" ? I18n.text("flow.back.home") : ""
            onActivated: if (bar.confirmHome()) Shell.returnWorkspaceHome()
        }

        // fps：mono 小字（沿用 FrameMonitor 的真实读数，保持 objectName 兼容）
        Text {
            objectName: "frameRateBadge"
            Layout.alignment: Qt.AlignVCenter
            text: Shell.frameRate.label.replace("FPS", "fps")
            textFormat: Text.PlainText
            color: Shell.frameRate.state === 3 ? Shell.theme.failure
                 : Shell.frameRate.state === 2 ? Shell.theme.warning
                 : Shell.theme.textSecondary
            font.pixelSize: 11
            font.family: "Cascadia Mono, Consolas"
        }

        Text {
            Layout.alignment: Qt.AlignVCenter
            text: "|"
            color: Shell.theme.border
            font.pixelSize: 11
        }

        // 「设置」文字按钮（.btn-mini）
        MiniTextButton {
            objectName: "settingsButton"
            Layout.alignment: Qt.AlignVCenter
            label: Shell.settings.labelTitle
            onActivated: {
                if (Shell.page === 0) Shell.settings.section = 0
                Shell.openSettings()
            }
        }
    }
}
