import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

FxButton {
    id: entry
    required property var controller
    readonly property var batch: controller.productionBatch
    readonly property string status: batch.status || ""
    readonly property bool running: status === "starting" || status === "running" || status === "stopping"
    readonly property bool finished: status === "completed" || status === "stopped"
    function t(key, params) { return I18n.text("production.series." + key, params || {}) }

    objectName: "airProductionBatch"
    tier: "header"
    enabled: controller.hasSession && !controller.toolsWorkflow
             && (running || finished || !controller.airGenerationRestriction)
    label: running && batch.total ? t("button_progress", {done: batch.completed || 0, total: batch.total})
                                  : (finished ? t("button_result") : t("button"))
    onActivated: {
        if (!running && !finished) controller.previewProductionBatch()
        dialog.open()
    }
    onVisibleChanged: { if (!visible && dialog.visible) dialog.close() }

    Popup {
        id: dialog
        objectName: "airProductionBatchDialog"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(610, parent ? parent.width - 32 : 610)
        padding: Shell.theme.spaceLg
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        readonly property bool warning: !entry.running && !entry.finished && entry.status !== "error"
        onOpened: dismiss.forceActiveFocus()
        onClosed: entry.controller.dismissProductionPreview()
        background: Rectangle {
            color: Shell.theme.surface; radius: Shell.theme.radiusLg; border.color: Shell.theme.borderStrong
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            Text {
                Layout.fillWidth: true
                text: dialog.warning ? entry.t("warning_title") : entry.t("button")
                font.pixelSize: Shell.theme.fontSubtitle; font.weight: Font.DemiBold
                color: Shell.theme.text; wrapMode: Text.Wrap
            }
            Text {
                visible: dialog.warning
                Layout.fillWidth: true
                text: entry.t("warning")
                textFormat: Text.PlainText; wrapMode: Text.Wrap
                color: Shell.theme.text; font.pixelSize: Shell.theme.fontBody
            }
            Text {
                visible: entry.status === "confirm" && entry.batch.replace_count > 0
                Layout.fillWidth: true
                text: entry.t("replace", {count: entry.batch.replace_count || 0})
                color: Shell.theme.accentText; font.weight: Font.DemiBold; wrapMode: Text.Wrap
            }
            Text {
                visible: entry.running || entry.finished || entry.status === "error"
                Layout.fillWidth: true
                text: {
                    if (entry.status === "error") return entry.batch.detail || ""
                    if (entry.finished) return entry.t(entry.status, {done: entry.batch.succeeded || 0,
                        failed: entry.batch.failed || 0, manual: entry.batch.manual || 0, missing: entry.batch.missing || 0,
                        remaining: (entry.batch.total || 0) - (entry.batch.completed || 0)})
                    if (entry.status === "starting") return entry.t("starting")
                    if (entry.status === "stopping") return entry.t("stopping", {file: entry.batch.filename || ""})
                    return entry.t("progress", {done: entry.batch.completed || 0, total: entry.batch.total || 0,
                        index: entry.batch.current_index || 0, file: entry.batch.filename || ""})
                }
                color: Shell.theme.text; textFormat: Text.PlainText; wrapMode: Text.Wrap
            }
            ScrollView {
                id: remedies
                visible: entry.finished && (entry.batch.manual_items || []).length > 0
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(160, remedyList.implicitHeight)
                contentWidth: availableWidth
                clip: true
                Column {
                    id: remedyList
                    width: remedies.availableWidth
                    spacing: 4
                    Repeater {
                        model: entry.batch.manual_items || []
                        delegate: RowLayout {
                            required property var modelData
                            width: remedyList.width
                            Text {
                                Layout.fillWidth: true
                                text: modelData.filename
                                color: Shell.theme.text
                                textFormat: Text.PlainText
                                elide: Text.ElideMiddle
                            }
                            FxButton {
                                objectName: "batchManualRecovery"
                                compact: true
                                label: entry.t("manual_action")
                                onActivated: {
                                    dialog.close()
                                    entry.controller.openAirRowRecovery(modelData.item_id, modelData.failure_id)
                                }
                            }
                        }
                    }
                }
            }
            ScrollView {
                id: issues
                readonly property string details: (entry.batch.failures || []).map(row =>
                    entry.t("failure", {file: row.filename, reason: row.detail})).concat(
                    (entry.batch.missing_items || []).map(file => entry.t("missing", {file: file}))).join("\n")
                visible: entry.finished && details.length > 0
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(150, detailsText.implicitHeight)
                contentWidth: availableWidth; clip: true
                Text {
                    id: detailsText
                    width: issues.availableWidth; text: issues.details; textFormat: Text.PlainText
                    wrapMode: Text.WrapAnywhere; color: Shell.theme.textSecondary
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: Shell.theme.spaceSm
                Item { Layout.fillWidth: true }
                FxButton {
                    id: dismiss
                    objectName: "airProductionBatchDismiss"
                    label: I18n.text(dialog.warning ? "common.cancel" : "home.close")
                    onActivated: dialog.close()
                }
                FxButton {
                    objectName: "airProductionBatchStart"
                    visible: dialog.warning; enabled: entry.status === "confirm" && !entry.controller.airGenerationRestriction
                    label: entry.t("accept")
                    onActivated: entry.controller.confirmProductionBatch()
                }
                FxButton {
                    visible: entry.running; enabled: entry.status === "running"
                    label: entry.t("stop")
                    onActivated: entry.controller.stopProductionBatch()
                }
                FxButton {
                    visible: entry.finished
                    label: entry.t("again")
                    onActivated: { entry.controller.previewProductionBatch(); dismiss.forceActiveFocus() }
                }
            }
        }
    }
}
