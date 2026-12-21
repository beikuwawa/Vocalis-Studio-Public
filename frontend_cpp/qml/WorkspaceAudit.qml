pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

// 单套只读已打开项目的画布回执和事件。检查、分配与构建交给原校对打包页。
ScrollView {
    id: view
    objectName: "workspaceAudit"
    required property var workflow
    readonly property var pack: Shell.pack
    readonly property var overview: Shell.client.canvasOverview
    readonly property bool ready: overview.available === true && overview.project.id === Shell.client.openedProjectId
    readonly property var lane: ready ? overview.lanes.find(row => row.id === Shell.training.currentSpeakerId) : null
    readonly property var shared: ready ? overview.shared : ({})
    readonly property var production: shared.production || ({})
    readonly property var audit: shared.audit || ({})
    readonly property var build: shared.build || ({})
    readonly property bool bound: audit.session === true && pack.hasProject
    readonly property bool narrow: availableWidth < 900
    readonly property string taskLog: {
        const selected = Shell.training.selectedTaskId
        if (!lane || !Shell.canvasSpeakerReady || !selected) return ""
        const kind = Shell.training.selectedTaskRawKind
        if ((kind === "gpt_train" || kind === "sovits_train") &&
                workflow.station(kind.split("_")[0]).task_id !== selected) return ""
        return Shell.training.detailLogTail.join("\n")
    }

    function focusAudit() {
        const scroll = contentItem as Flickable
        if (scroll) scroll.contentY = scroll.originY
        auditAction.forceActiveFocus(Qt.OtherFocusReason)
    }
    function tone(code) {
        if (code === "done") return Shell.theme.success
        if (code === "failed" || code === "blocked") return Shell.theme.danger
        if (code === "running" || code === "active" || code === "stale") return Shell.theme.accentText
        return Shell.theme.textSecondary
    }
    function status(code) {
        return ({idle:qsTr("未开始"), active:qsTr("部分完成"), running:qsTr("进行中"),
                 done:qsTr("已完成"), failed:qsTr("失败"), cancelled:qsTr("已取消"),
                 blocked:qsTr("需处理"), stale:qsTr("结果过期")})[code] || qsTr("待核实")
    }

    clip: true
    leftPadding: width < 800 ? 14 : 28
    rightPadding: leftPadding
    topPadding: 20
    bottomPadding: 16
    contentWidth: availableWidth
    contentHeight: mainColumn.implicitHeight
    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
    ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }

    component Note: Text {
        Layout.fillWidth: true
        visible: text !== ""
        textFormat: Text.PlainText
        font.pixelSize: Shell.theme.fontCaption
        color: Shell.theme.textSecondary
        wrapMode: Text.Wrap
        lineHeight: 1.24
    }
    component SummaryRow: ColumnLayout {
        id: row
        required property string title
        required property string code
        property string badge: view.status(code)
        property string detail
        property real progress: -1
        Layout.fillWidth: true
        spacing: 4
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true
                text: row.title
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.Medium
                color: Shell.theme.text
            }
            Text {
                text: row.badge
                color: view.tone(row.code)
                font.pixelSize: Shell.theme.fontCaption
            }
        }
        FxProgressBar {
            Layout.fillWidth: true
            visible: row.code === "running"
            active: visible
            indeterminate: row.progress < 0
            value: indeterminate ? 0 : row.progress
        }
        Note {
            text: row.detail
            color: row.code === "failed" ? Shell.theme.danger : Shell.theme.textSecondary
        }
    }
    component LogView: Flickable {
        id: pane
        required property string lines
        Layout.fillWidth: true
        Layout.preferredHeight: Math.min(240, log.implicitHeight)
        visible: lines !== ""
        contentWidth: width
        contentHeight: log.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        property bool followTail: true
        onMovementEnded: followTail = atYEnd
        onContentHeightChanged: if (followTail) contentY = Math.max(0, contentHeight - height)
        ScrollBar.vertical: VScrollBar {
            hoverEnabled: true; policy: ScrollBar.AsNeeded
            onPressedChanged: if (!pressed) pane.followTail = pane.atYEnd
        }
        TextEdit {
            id: log
            width: parent.width - 16
            readOnly: true
            selectByMouse: true
            textFormat: TextEdit.PlainText
            wrapMode: TextEdit.Wrap
            color: Shell.theme.textSecondary
            font.family: "Consolas"
            font.pixelSize: Shell.theme.fontCaption
            text: pane.lines
        }
    }

    ColumnLayout {
        id: mainColumn
        width: view.availableWidth
        spacing: Shell.theme.spaceLg
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true
                text: qsTr("审计与日志")
                font.pixelSize: 20
                font.weight: Font.DemiBold
                color: Shell.theme.text
                elide: Text.ElideRight
            }
            FxButton {
                id: auditAction
                objectName: "workspaceAuditOpen"
                label: qsTr("产物审计")
                onActivated: Shell.setPage(9)
            }
            FxButton {
                objectName: "workspaceAuditBank"
                label: Shell.client.openedCategory === "air" ? qsTr("空战分配与 Bank 构建") : qsTr("前往 Bank 构建")
                onActivated: Shell.setPage(11)
            }
        }
        GridLayout {
            Layout.fillWidth: true
            columns: view.narrow ? 1 : 2
            columnSpacing: Shell.theme.spaceLg
            rowSpacing: Shell.theme.spaceLg
            PanelCard {
                objectName: "workspaceAuditResults"
                solidFace: true
                Layout.alignment: Qt.AlignTop
                Layout.preferredWidth: view.narrow ? mainColumn.width : mainColumn.width * 0.54
                title: qsTr("产物审计")
                statusText: view.lane ? [view.lane.name, view.lane.version].filter(Boolean).join(" · ") : ""
                Note { text: view.lane ? "" : qsTr("暂未取得当前说话人的任务记录") }
                Repeater {
                    model: view.lane ? ["dataset", "asr", "format", "sovits", "gpt", "audition"] : []
                    delegate: SummaryRow {
                        id: stage
                        required property string modelData
                        objectName: "auditStage_" + modelData
                        readonly property bool training: modelData === "gpt" || modelData === "sovits"
                        readonly property var snapshot: view.lane ? view.workflow.station(modelData) : ({})
                        property var delta: null
                        onSnapshotChanged: delta = null
                        readonly property var result: delta || snapshot
                        readonly property var epochs: code === "running" && training
                            ? result.epochs || (result.task_id === Shell.training.selectedTaskId ? Shell.training.progressSnapshot : null)
                            : null
                        title: ({dataset:qsTr("数据集"), asr:qsTr("打标文件"), format:qsTr("数据集格式化"),
                                 sovits:qsTr("SoVITS 训练"), gpt:qsTr("GPT 训练"), audition:qsTr("组合 / 试听")})[modelData]
                        code: result.state || "unknown"
                        badge: {
                            if (epochs?.total_epochs > 0 && epochs.completed_epochs !== undefined)
                                return qsTr("%1 / %2 轮 · 进行中").arg(epochs.completed_epochs).arg(epochs.total_epochs)
                            if (code === "running" || code === "failed" || code === "blocked" || code === "cancelled")
                                return view.status(code)
                            if (modelData === "dataset")
                                return result.count ? qsTr("%1 个音频文件").arg(result.count) : qsTr("暂无音频")
                            if (modelData === "audition" && view.lane)
                                return view.lane.model?.configured ? qsTr("已配置") : qsTr("未配置")
                            if (code === "done" && (modelData === "gpt" || modelData === "sovits"))
                                return qsTr("已登记 %1 个权重").arg(result.count)
                            if (result.total > 0)
                                return qsTr("%1 / %2 · %3").arg(result.count).arg(result.total).arg(view.status(code))
                            return view.status(code)
                        }
                        detail: result.error || result.message || (result.detail === "dataset_missing" ? qsTr("未找到数据集目录") : "")
                        progress: epochs?.fraction ?? result.progress ?? -1
                        Connections {
                            target: Shell.client
                            enabled: !stage.training
                            function onTrainingEvent(op, payload) {
                                const change = payload.canvas_task
                                if (op !== "task.changed" || !change || change.key !== stage.modelData || !view.lane
                                    || payload.project_id !== Shell.client.openedProjectId
                                    || payload.speaker_id !== view.lane.id
                                    || (view.lane.version && view.lane.version !== change.version)
                                    || change.fields.created < stage.result.created) return
                                stage.delta = Object.assign({epochs: payload.training_progress}, change.fields)
                            }
                        }
                    }
                }
            }
            ColumnLayout {
                Layout.alignment: Qt.AlignTop
                Layout.fillWidth: true
                Layout.preferredWidth: view.narrow ? mainColumn.width : mainColumn.width * 0.46
                spacing: Shell.theme.spaceLg
                PanelCard {
                    solidFace: true
                    title: qsTr("项目成品")
                    SummaryRow {
                        title: qsTr("音频制作")
                        code: view.production.state || "unknown"
                        detail: view.production.total > 0
                            ? qsTr("未制作 %1 · 未导出 %2 · 已导出 %3 / %4").arg(view.production.not_generated)
                              .arg(view.production.not_exported).arg(view.production.exported).arg(view.production.total)
                            : qsTr("暂无可核实的成品记录")
                    }
                    SummaryRow {
                        title: qsTr("成品核对")
                        code: view.audit.stale ? "stale" : view.bound
                            ? (({running:"running", passed:"done", issues:"blocked", failed:"failed"})[view.pack.auditStatus] || "unknown")
                            : view.audit.state || "unknown"
                        badge: code === "unknown" ? qsTr("未核对") : code === "done" ? qsTr("通过") : view.status(code)
                        detail: view.audit.stale ? qsTr("上次核对结果已过期")
                              : !view.bound ? "" : code === "running" ? view.pack.jobText
                              : code === "blocked" ? view.pack.auditIssueText : view.pack.auditLeadText
                        progress: view.pack.jobTotal > 0 ? view.pack.jobDone / view.pack.jobTotal : -1
                    }
                    SummaryRow {
                        title: qsTr("Bank 构建")
                        readonly property var receipt: view.bound ? view.pack.lastBuild : ({})
                        code: {
                            if (view.bound && view.pack.building) return "running"
                            if (receipt.status === "failed" || receipt.bank_save_status === "failed") return "failed"
                            if (receipt.status === "cancelled") return "cancelled"
                            if (view.build.state === "running")
                                return receipt.status === "succeeded" && receipt.bank_save_status === "succeeded" ? "done" : "unknown"
                            return view.build.state || "unknown"
                        }
                        badge: code === "unknown" ? qsTr("未构建") : code === "active" && view.build.historical
                            ? qsTr("有历史产物") : view.status(code)
                        detail: code === "running" ? view.pack.jobText : code === "failed" ? receipt.message || view.build.detail || ""
                              : code === "done" ? receipt.bank_directory || view.build.directory || "" : view.build.directory || ""
                        progress: view.pack.jobTotal > 0 ? view.pack.jobDone / view.pack.jobTotal : -1
                    }
                }
                PanelCard {
                    solidFace: true
                    title: qsTr("任务与打包日志")
                    Note { text: view.bound ? view.pack.errorDetail || view.pack.errorLabel : ""; color: Shell.theme.danger }
                    LogView { lines: view.taskLog }
                    LogView {
                        id: packLog
                        objectName: "workspaceAuditLog"
                        lines: view.bound ? view.pack.logText : ""
                    }
                    Note { text: !view.taskLog && !packLog.lines ? qsTr("暂无日志") : "" }
                }
            }
        }
    }
}
