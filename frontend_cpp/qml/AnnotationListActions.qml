import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import Vocalis 1.0

Item {
    id: actions
    objectName: "annotationListActions"
    required property bool active
    property bool reviewEnabled: true
    readonly property string owner: Shell.client.openedPath + "/" + Shell.training.currentSpeakerId
    readonly property bool hasRevision: Shell.annotate.snapshotSpeaker === Shell.training.currentSpeakerId
                                        && Shell.annotate.revision !== ""
    property string dialogOwner: ""
    property bool importing: false

    function chooseList() {
        dialogOwner = owner
        annotationFile.open()
    }
    function preview(path) {
        if (!active || Shell.annotate.importBusy || !Shell.annotate.hasSession) return
        importing = true
        Shell.annotate.previewImport(path, Shell.training.draftAudioDir, Shell.training.currentSpeakerId)
    }
    function beginReview() {
        if (hasRevision) Shell.annotate.openReview()
        else if (Shell.training.draftListPath) preview(Shell.training.draftListPath)
        else chooseList()
    }
    function exportList() {
        if (!hasRevision) return
        dialogOwner = owner
        exportDialog.open()
    }
    function dismiss() {
        if (!importing) return
        importing = false
        importMapping.close()
        Shell.annotate.dismissImport()
    }
    onOwnerChanged: dismiss()
    onActiveChanged: if (!active) dismiss()

    AnnotationReviewDialog { id: annotationEditor; controller: Shell.annotate.editor }
    Connections {
        target: Shell.annotate.editor
        function onOpenRequested() { if (actions.active && actions.reviewEnabled) annotationEditor.open() }
        function onCloseRequested() { annotationEditor.close() }
    }
    FileDialog {
        id: annotationFile
        title: qsTr("导入 .list")
        nameFilters: ["Annotation (*.list)"]
        onAccepted: if (actions.dialogOwner === actions.owner) actions.preview(Shell.localPath(selectedFile))
    }
    FileDialog {
        id: exportDialog
        title: I18n.text("flow.asr.export_list")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "list"
        onAccepted: if (actions.active && actions.hasRevision && actions.dialogOwner === actions.owner)
                        Shell.annotate.exportList(Shell.localPath(selectedFile))
    }
    FolderDialog {
        id: audioFolder
        title: qsTr("选择清单中音频所在的目录")
        onAccepted: if (importMapping.visible) importMapping.chosen = Shell.localPath(selectedFolder)
    }
    Connections {
        target: Shell.annotate
        enabled: actions.active && actions.importing
        function onImportPrepared(preview) {
            importMapping.preview = preview
            importMapping.chosen = ""
            importMapping.selected = preview.source_labels.length === 1 ? 0 : -1
            importMapping.open()
        }
        function onListImported(snapshot) {
            Shell.training.applyImportedAnnotation(snapshot)
            if (Shell.dataset && Shell.dataset.hasSession) Shell.dataset.reload()
            actions.importing = false
            importMapping.close()
        }
    }
    component Caption: Text {
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.WrapAnywhere
        Layout.fillWidth: true
    }
    Popup {
        id: importMapping
        objectName: "annotationImportMapping"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(500, parent ? parent.width - 32 : 500)
        modal: true; dim: true; focus: true; padding: 20
        property var preview: ({})
        property int selected: -1
        property string chosen: ""
        readonly property var location: (preview.source_locations || [])[selected] || ({})
        readonly property string directory: chosen || location.audio_dir || ""
        onSelectedChanged: chosen = ""
        closePolicy: Shell.annotate.importBusy ? Popup.NoAutoClose : Popup.CloseOnEscape
        onClosed: actions.dismiss()
        background: Rectangle { color: Shell.theme.surface; radius: 12; border.color: Shell.theme.border }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            Text { text: qsTr("导入标注清单"); color: Shell.theme.text; font.pixelSize: Shell.theme.fontSubtitle; font.weight: Font.DemiBold }
            Caption { text: importMapping.preview.list_path || ""; maximumLineCount: 2; elide: Text.ElideMiddle }
            Caption { text: qsTr("来源说话人") }
            FxComboBox {
                objectName: "annotationImportSource"
                Layout.fillWidth: true; elideOptions: true
                model: importMapping.preview.source_labels || []
                currentIndex: importMapping.selected
                label: currentIndex >= 0 ? model[currentIndex] : qsTr("选择一个来源说话人")
                enabled: !Shell.annotate.importBusy
                onActivated: function(index) { importMapping.selected = index }
            }
            Caption { text: qsTr("导入到当前项目说话人：%1").arg(importMapping.preview.speaker_name || importMapping.preview.speaker_id || "") }
            Caption {
                objectName: "annotationImportDirectory"
                visible: importMapping.selected >= 0
                text: importMapping.directory ? qsTr("音频目录：%1").arg(importMapping.directory)
                                              : importMapping.location.reason || ""
                color: importMapping.directory ? Shell.theme.textSecondary : Shell.theme.warning
            }
            RowLayout {
                visible: importMapping.selected >= 0
                enabled: !Shell.annotate.importBusy
                FxButton {
                    objectName: "annotationImportBrowse"
                    label: qsTr("选择音频目录")
                    onActivated: audioFolder.open()
                }
                FxButton {
                    visible: !!importMapping.preview.audio_dir && importMapping.preview.audio_dir !== importMapping.directory
                    label: qsTr("使用当前目录")
                    onActivated: importMapping.chosen = importMapping.preview.audio_dir
                }
            }
            Caption {
                text: Shell.annotate.errorText || Shell.annotate.errorLabel
                visible: text !== ""
                color: Shell.theme.failure
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                FxButton { label: I18n.text("settings.cancel"); enabled: !Shell.annotate.importBusy; onActivated: importMapping.close() }
                PrimaryButton {
                    objectName: "annotationConfirmImport"
                    label: qsTr("确认并导入")
                    enabled: !Shell.annotate.importBusy && importMapping.selected >= 0 && !!importMapping.directory
                    onActivated: Shell.annotate.confirmImport(importMapping.preview.source_labels[importMapping.selected], importMapping.directory)
                }
            }
        }
    }
}
