// Existing migration plan/transaction; Root owns its single Popup host.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import Vocalis 1.0

Item {
    id: panel
    objectName: "projectMigrationDialog"
    property var controller: Shell.tools
    property bool closeAfterCancel: false
    property string recoveryAction: "resume"
    property string requestedMode: "auto"
    implicitWidth: 780
    implicitHeight: 600
    signal closed()
    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }
    function openForProject(source, recoveryRecord) {
        closeAfterCancel = false
        controller.migrationOpenProject(source || "", recoveryRecord || "")
    }
    function openRecovery() { recoveryAction = "resume"; recoveryDialog.open() }
    function requestClose() {
        controller.migrationConfirm(false)
        if (controller.migrationRunning) {
            closeAfterCancel = true
            controller.migrationCancel()
        } else closed()
    }
    Connections {
        target: controller
        function onStateChanged() {
            if (panel.closeAfterCancel && !controller.migrationRunning) {
                panel.closeAfterCancel = false
                panel.closed()
            }
        }
    }
    Dialogs.FolderDialog {
        id: sourceDialog
        title: panel.tr("tools.migration.pick")
        onAccepted: controller.migrationChooseSource(selectedFolder)
    }
    Dialogs.FolderDialog {
        id: destinationDialog
        title: panel.tr("migration.pick_destination")
        onAccepted: controller.migrationChooseDestination(selectedFolder)
    }
    Dialogs.FileDialog {
        id: recoveryDialog
        title: panel.tr("migration.pick_record")
        fileMode: Dialogs.FileDialog.OpenFile
        onAccepted: {
            controller.migrationChooseRecord(selectedFile)
            if (panel.recoveryAction === "rollback") controller.migrationRollbackReview()
            else controller.migrationResume()
        }
    }
    ColumnLayout {
        anchors.fill: parent
        spacing: 10
        Text {
            Layout.fillWidth: true
            text: panel.tr("migration.title")
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontTitle
            font.weight: Font.DemiBold
        }
        Text {
            Layout.fillWidth: true
            text: panel.tr("migration.readonly_note")
            color: Shell.theme.textSecondary
            wrapMode: Text.WordWrap
            font.pixelSize: Shell.theme.fontCaption
        }
        RowLayout {
            Layout.fillWidth: true
            Text { text: panel.tr("migration.source"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption }
            Text {
                objectName: "migrationSourcePath"
                Layout.fillWidth: true
                text: controller.migrationSource || panel.tr("tools.migration.source_missing")
                textFormat: Text.PlainText
                color: Shell.theme.text
                wrapMode: Text.WrapAnywhere
            }
            FxButton { compact: true; label: panel.tr("tools.migration.pick"); enabled: !controller.migrationRunning; onActivated: sourceDialog.open() }
        }
        RowLayout {
            Layout.fillWidth: true
            Text { text: panel.tr("migration.mode"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption }
            FxComboBox {
                objectName: "migrationMode"
                Layout.fillWidth: true
                property var modeCodes: ["auto", "compact", "copy"]
                model: [panel.tr("migration.mode_auto"), panel.tr("migration.mode_compact"), panel.tr("migration.mode_copy")]
                currentIndex: modeCodes.indexOf(panel.requestedMode)
                label: model[currentIndex] || ""
                enabled: !controller.migrationRunning
                onActivated: {
                    panel.requestedMode = modeCodes[index]
                    controller.migrationReset()
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            Text { text: panel.tr("migration.destination"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption }
            FxTextField {
                objectName: "migrationDestination"
                Layout.fillWidth: true
                text: controller.migrationRequestedDestination
                placeholderText: panel.tr("migration.default_destination")
                enabled: !controller.migrationRunning && panel.requestedMode !== "compact"
                onTextEdited: controller.migrationRequestedDestination = text
            }
            FxButton { compact: true; label: panel.tr("common.change"); enabled: !controller.migrationRunning && panel.requestedMode !== "compact"; onActivated: destinationDialog.open() }
        }
        Text {
            Layout.fillWidth: true
            visible: controller.migrationDestination !== ""
            text: controller.migrationDestination
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            wrapMode: Text.WrapAnywhere
        }
        Text {
            Layout.fillWidth: true
            visible: controller.migrationBackup !== ""
            text: panel.tr("migration.backup") + "\n" + controller.migrationBackup
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            wrapMode: Text.WrapAnywhere
        }
        Text {
            Layout.fillWidth: true
            visible: controller.migrationRecordPath !== ""
            text: controller.migrationRecordPath
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            wrapMode: Text.WrapAnywhere
            font.pixelSize: Shell.theme.fontCaption
        }
        RowLayout {
            Layout.fillWidth: true
            FxComboBox {
                objectName: "migrationDetailsKind"
                Layout.fillWidth: true
                model: controller.migrationDetailLabels
                currentIndex: controller.migrationDetailIndex
                label: model[currentIndex] || ""
                enabled: !controller.migrationRunning && (controller.migrationPhase === "planned" || controller.migrationPhase === "rollback_review")
                onActivated: controller.migrationSelectDetails(index)
            }
            Text { text: controller.migrationDetailSummary; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption }
            FxButton { compact: true; label: "‹"; enabled: controller.migrationDetailsPrevious; onActivated: controller.migrationDetailsPage(-1) }
            FxButton { compact: true; label: "›"; enabled: controller.migrationDetailsNext; onActivated: controller.migrationDetailsPage(1) }
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 140
            color: Shell.theme.surface
            radius: Shell.theme.radiusMd
            border.width: 1
            border.color: Shell.theme.border
            ListView {
                objectName: "migrationDetails"
                anchors.fill: parent
                anchors.margins: 10
                clip: true
                spacing: 8
                model: controller.migrationDetailLines
                ScrollBar.vertical: VScrollBar { }
                delegate: Text {
                    required property string modelData
                    width: ListView.view.width - 10
                    text: modelData
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontCaption
                    wrapMode: Text.WrapAnywhere
                }
            }
            Text {
                anchors.centerIn: parent
                width: parent.width - 24
                horizontalAlignment: Text.AlignHCenter
                visible: controller.migrationDetailsLoading || controller.migrationDetailLines.length === 0
                text: panel.tr(controller.migrationDetailsLoading ? "common.loading" : "migration.empty_report")
                color: Shell.theme.textSecondary
                wrapMode: Text.WordWrap
            }
        }
        ProgressBar { Layout.fillWidth: true; visible: controller.migrationRunning; from: 0; to: 1; value: controller.migrationProgress }
        Text {
            objectName: "migrationStatus"
            Layout.fillWidth: true
            text: controller.migrationError || controller.migrationStage || controller.migrationSummaryText
            textFormat: Text.PlainText
            color: controller.migrationError !== "" ? Shell.theme.failure : Shell.theme.textSecondary
            wrapMode: Text.WrapAnywhere
        }
        Flow {
            Layout.fillWidth: true
            implicitHeight: childrenRect.height
            spacing: 8
            FxButton {
                objectName: "migrationRollback"
                label: panel.tr("migration.restore_original")
                enabled: !controller.migrationRunning
                onActivated: {
                    if (controller.migrationRecordPath) controller.migrationRollbackReview()
                    else { panel.recoveryAction = "rollback"; recoveryDialog.open() }
                }
            }
            FxButton { objectName: "migrationResume"; label: panel.tr("migration.resume"); enabled: !controller.migrationRunning; onActivated: panel.openRecovery() }
            FxButton { objectName: "migrationRecover"; visible: controller.migrationPhase === "published_index_pending"; label: panel.tr("migration.recover_index"); enabled: !controller.migrationRunning; onActivated: controller.migrationRecover() }
            FxButton { objectName: "migrationPlan"; mode: 3; label: panel.tr("tools.migration.plan"); enabled: controller.migrationSource !== "" && !controller.migrationRunning; onActivated: controller.migrationPlan(panel.requestedMode) }
            FxButton { objectName: "migrationExecute"; label: panel.tr(controller.migrationPhase === "rollback_review" ? "migration.restore_original" : "tools.migration.execute"); enabled: controller.migrationCanExecute && !controller.migrationDetailsLoading; onActivated: controller.migrationExecute() }
            FxButton { objectName: "migrationClose"; label: panel.tr(controller.migrationRunning ? "migration.cancel_wait" : "common.close"); enabled: controller.migrationPhase !== "cancelling"; onActivated: panel.requestClose() }
        }
    }
    // 确认弹窗外壳用 FxDialog，绑定与 objectName 保留
    FxDialog {
        id: confirmation
        objectName: "migrationConfirm"
        visible: panel.visible && controller.migrationConfirmationVisible
        width: Math.min(560, panel.width - 24)
        closePolicy: Popup.CloseOnEscape
        description: controller.migrationConfirmationText
        onOpened: cancelConfirmation.forceActiveFocus()
        onClosed: controller.migrationConfirm(false)
        actions: [
            FxButton { id: cancelConfirmation; objectName: "migrationConfirmCancel"; label: panel.tr("common.cancel"); onActivated: controller.migrationConfirm(false) },
            FxButton { objectName: "migrationConfirmApply"; label: panel.tr("migration.confirm_action"); onActivated: controller.migrationConfirm(true) }
        ]
    }
}
