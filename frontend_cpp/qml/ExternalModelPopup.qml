import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import Vocalis 1.0

Popup {
    id: externalModelPopup
    objectName: "externalModelPopup"
    component Caption: Text {
        textFormat: Text.PlainText; color: "#8b8176"; font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.Wrap; Layout.fillWidth: true
    }
    FileDialog {
        id: externalGptDialog
        title: I18n.text("flow.models.external.gpt")
        nameFilters: ["GPT (*.ckpt)"]
        onAccepted: { externalModelPopup.gptId = ""; externalModelPopup.gptPath = Shell.localPath(selectedFile) }
    }
    FileDialog {
        id: externalSovitsDialog
        title: I18n.text("flow.models.external.sovits")
        nameFilters: ["SoVITS (*.pth)"]
        onAccepted: {
            externalModelPopup.sovitsId = ""
            externalModelPopup.basePath = ""
            externalModelPopup.sovitsPath = Shell.localPath(selectedFile)
        }
    }
    FileDialog {
        id: externalBaseDialog
        title: I18n.text("flow.models.external.base")
        nameFilters: ["SoVITS (*.pth)"]
        onAccepted: externalModelPopup.basePath = Shell.localPath(selectedFile)
    }
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(610, parent.width - 32)
    height: Math.min(parent.height - 32, externalFields.implicitHeight + topPadding + bottomPadding)
    modal: true; dim: true; focus: true; padding: 22
    closePolicy: Shell.infer.externalModelBusy ? Popup.NoAutoClose : Popup.CloseOnEscape
    property string gptPath: ""
    property string sovitsPath: ""
    property string basePath: ""
    readonly property var inspection: Shell.infer.externalInspection
    property string gptId: ""
    property string sovitsId: ""
    property var candidates: ({})
    readonly property bool projectPair: !!gptId && !!sovitsId
    readonly property string effectiveSovits: sovitsId
        ? ((candidates.sovits || []).find(row => row.id === sovitsId) || {}).path || "" : sovitsPath
    function candidateLabel(item) {
        const name = item.path.replace(/\\/g, "/").split("/").pop()
        if (item.origin === "local_gsv") return name + " · " + item.detail
        return (item.epoch > 0 ? "Epoch " + item.epoch + " · " : "") + name
               + " · " + item.task_id.substring(0, 8)
    }
    property string speakerId: ""
    property string speakerName: ""
    property string version: ""
    property bool pathsLoaded: false
    property var returningDraft: null
    function queueInspection() {
        inspectionTimer.stop()
        Shell.infer.clearExternalInspection()
        if (visible && pathsLoaded && !projectPair && effectiveSovits.trim().toLowerCase().endsWith(".pth"))
            inspectionTimer.restart()
    }
    onEffectiveSovitsChanged: queueInspection()
    onProjectPairChanged: queueInspection()
    onBasePathChanged: queueInspection()
    onPathsLoadedChanged: queueInspection()
    onClosed: { pathsLoaded = false; inspectionTimer.stop() }
    Timer {
        id: inspectionTimer
        interval: 180
        onTriggered: Shell.infer.inspectExternalModel(externalModelPopup.effectiveSovits, externalModelPopup.basePath)
    }
    readonly property bool production: (Shell.patchDeskActive || (Shell.workspaceTabsVisible && Shell.workspaceTab === 1))
                                          && Shell.client.openedWorkflow === "gsv"
    readonly property string ownerSpeaker: production ? Shell.infer.productionSpeakerId : Shell.training.currentSpeakerId
    readonly property string ownerVersion: production ? Shell.infer.productionModelVersion : Shell.training.versionLabel
    property int sourceTab: -1
    property var canvasSelection: null
    property string browseRole: ""
    property string focusRole: ""
    function configure(returnFromMenu, tab = -1, selection = null, browse = "", focusPath = "") {
        focusRole = focusPath
        browseRole = browse
        sourceTab = tab
        canvasSelection = selection
        if (!returnFromMenu) returningDraft = null
        pathsLoaded = false
        basePath = ""
        gptPath = ""
        sovitsPath = ""
        gptId = ""
        sovitsId = ""
        candidates = ({})
        speakerId = ownerSpeaker
        speakerName = production ? Shell.infer.productionSpeakerName : Shell.training.speakerLabel
        version = ownerVersion
        if (!version) {
            Shell.showSpeakerPreselection(speakerId)
            return
        }
        open()
        Shell.infer.loadExternalModel(speakerId, version)
    }
    Connections {
        target: Shell
        function onExternalModelRequested(resumeDraft) { externalModelPopup.configure(resumeDraft) }
    }
    Connections {
        target: Shell.infer
        function onExternalModelChanged() {
            const config = Shell.infer.externalModel
            if (!externalModelPopup.visible || externalModelPopup.pathsLoaded || !config.version) return
            externalModelPopup.gptPath = config.gpt_path || ""
            externalModelPopup.sovitsPath = config.sovits_path || ""
            externalModelPopup.basePath = config.base_path || ""
            const candidates = Object.assign({}, config.trained_candidates || ({}))
            const initial = config.trained_initial || ({})
            externalModelPopup.gptId = initial.gpt || ""
            externalModelPopup.sovitsId = initial.sovits || ""
            if (externalModelPopup.sourceTab >= 0) {
                const external = externalModelPopup.sourceTab === 1
                const chosen = externalModelPopup.canvasSelection || ({})
                for (const role of ["gpt", "sovits"]) {
                    const rows = (candidates[role] || []).filter(
                        row => (row.origin === "local_gsv") === external)
                    candidates[role] = rows
                    externalModelPopup[role + "Id"] = external ? "" : (chosen[role] || initial[role] || "")
                    externalModelPopup[role + "Path"] = external ? (chosen[role] || config[role + "_path"] || "") : ""
                }
                if (!external || (chosen.sovits && chosen.sovits !== config.sovits_path))
                    externalModelPopup.basePath = ""
            }
            externalModelPopup.candidates = candidates
            const pending = externalModelPopup.returningDraft
            if (pending && pending.project === Shell.client.openedPath
                    && pending.speaker === externalModelPopup.speakerId
                    && pending.version === config.version && !config.selection_recorded && !config.correction_from) {
                externalModelPopup.gptId = ""
                externalModelPopup.sovitsId = ""
                externalModelPopup.gptPath = pending.gpt
                externalModelPopup.sovitsPath = pending.sovits
            }
            externalModelPopup.returningDraft = null
            externalModelPopup.pathsLoaded = true
            if (externalModelPopup.browseRole === "gpt") externalGptDialog.open()
            else if (externalModelPopup.browseRole === "sovits") externalSovitsDialog.open()
            if (externalModelPopup.focusRole) {
                const input = externalModelPopup.focusRole === "gpt" ? gptInput : sovitsInput
                Qt.callLater(function() {
                    if (!externalModelPopup.visible || !input.visible) return
                    input.forceActiveFocus()
                    input.selectAll()
                })
            }
            externalModelPopup.browseRole = ""
        }
        function onExternalModelCommitted() { externalModelPopup.close() }
    }
    onOwnerSpeakerChanged: if (visible && speakerId !== ownerSpeaker) close()
    onOwnerVersionChanged: if (visible && version !== ownerVersion) close()
    Connections {
        target: Shell.client
        function onProjectOpened() {
            externalModelPopup.returningDraft = null
            if (externalModelPopup.visible) externalModelPopup.close()
        }
    }
    background: Rectangle { color: Shell.theme.surface; radius: 12; border.color: Shell.theme.border }
    contentItem: ScrollView {
      id: externalScroll
      clip: true
      contentWidth: availableWidth
      ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
      ColumnLayout {
        id: externalFields
        width: externalScroll.availableWidth
        spacing: 9
        Text {
            text: I18n.text("flow.models.external.configure")
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontSubtitle
            font.weight: Font.DemiBold
        }
        Caption { text: externalModelPopup.speakerName + " · " + externalModelPopup.version }
        Caption { text: I18n.text("flow.models.external.gpt") }
        FxComboBox {
            id: gptWeights
            objectName: "projectWeightGpt"
            Layout.fillWidth: true
            readonly property var rows: externalModelPopup.candidates.gpt || []
            readonly property int selectedRow: rows.findIndex(row => row.origin === "local_gsv"
                ? !externalModelPopup.gptId && row.path === externalModelPopup.gptPath : row.id === externalModelPopup.gptId)
            accessibleName: I18n.text("flow.models.external.gpt")
            visible: rows.length > 0
            enabled: externalModelPopup.pathsLoaded && !Shell.infer.externalModelBusy
            model: rows.map(row => externalModelPopup.candidateLabel(row)).concat(externalModelPopup.sourceTab === 0 ? [] : [I18n.text("flow.models.external.browse_other")])
            currentIndex: selectedRow >= 0 ? selectedRow : (externalModelPopup.gptPath ? rows.length : -1)
            label: currentIndex >= 0 ? model[currentIndex] : I18n.text("flow.models.choose")
            onActivated: function(index) {
                if (index >= rows.length) externalGptDialog.open()
                else if (rows[index].origin === "local_gsv") {
                    externalModelPopup.gptId = ""
                    externalModelPopup.gptPath = rows[index].path
                }
                else externalModelPopup.gptId = rows[index].id
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: externalModelPopup.sourceTab !== 0 && (gptWeights.rows.length === 0 || !externalModelPopup.gptId)
            enabled: externalModelPopup.pathsLoaded && !Shell.infer.externalModelBusy
            FxTextField {
                id: gptInput
                objectName: "externalGptPath"
                Layout.fillWidth: true
                Accessible.name: I18n.text("flow.models.external.gpt")
                text: externalModelPopup.gptPath
                onTextEdited: externalModelPopup.gptPath = text
            }
            FxButton {
                objectName: "externalGptBrowse"
                label: I18n.text("flow.models.external.browse")
                onActivated: externalGptDialog.open()
            }
        }
        Caption { text: I18n.text("flow.models.external.sovits") }
        FxComboBox {
            id: sovitsWeights
            objectName: "projectWeightSovits"
            Layout.fillWidth: true
            readonly property var rows: externalModelPopup.candidates.sovits || []
            readonly property int selectedRow: rows.findIndex(row => row.origin === "local_gsv"
                ? !externalModelPopup.sovitsId && row.path === externalModelPopup.sovitsPath : row.id === externalModelPopup.sovitsId)
            accessibleName: I18n.text("flow.models.external.sovits")
            visible: rows.length > 0
            enabled: externalModelPopup.pathsLoaded && !Shell.infer.externalModelBusy
            model: rows.map(row => externalModelPopup.candidateLabel(row)).concat(externalModelPopup.sourceTab === 0 ? [] : [I18n.text("flow.models.external.browse_other")])
            currentIndex: selectedRow >= 0 ? selectedRow : (externalModelPopup.sovitsPath ? rows.length : -1)
            label: currentIndex >= 0 ? model[currentIndex] : I18n.text("flow.models.choose")
            onActivated: function(index) {
                if (index >= rows.length) externalSovitsDialog.open()
                else if (rows[index].origin === "local_gsv") {
                    externalModelPopup.sovitsId = ""
                    externalModelPopup.basePath = ""
                    externalModelPopup.sovitsPath = rows[index].path
                }
                else externalModelPopup.sovitsId = rows[index].id
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: externalModelPopup.sourceTab !== 0 && (sovitsWeights.rows.length === 0 || !externalModelPopup.sovitsId)
            enabled: externalModelPopup.pathsLoaded && !Shell.infer.externalModelBusy
            FxTextField {
                id: sovitsInput
                objectName: "externalSovitsPath"
                Layout.fillWidth: true
                Accessible.name: I18n.text("flow.models.external.sovits")
                text: externalModelPopup.sovitsPath
                onTextEdited: { externalModelPopup.basePath = ""; externalModelPopup.sovitsPath = text }
            }
            FxButton {
                objectName: "externalSovitsBrowse"
                label: I18n.text("flow.models.external.browse")
                onActivated: externalSovitsDialog.open()
            }
        }
        Caption {
            objectName: "externalModelError"
            visible: text !== ""
            text: Shell.infer.externalModelError
            color: Shell.theme.failure
        }
        Caption {
            Layout.fillWidth: true
            visible: !!externalModelPopup.inspection.weight_type
            text: "SoVITS · " + (externalModelPopup.inspection.detected_version || I18n.text("flow.models.external.unknown"))
                  + " · " + (externalModelPopup.inspection.weight_type === "lora" ? "LoRA"
                          : I18n.text(externalModelPopup.inspection.weight_type === "full"
                                   ? "flow.models.external.full" : "flow.models.external.unknown"))
        }
        Caption {
            Layout.fillWidth: true
            text: externalModelPopup.inspection.error_detail || ""
            visible: !!text
            wrapMode: Text.Wrap
            color: Shell.theme.failure
        }
        RowLayout {
            visible: !!externalModelPopup.inspection.mismatch
            FxButton {
                objectName: "externalReturnPreselection"
                label: I18n.text("flow.models.external.preselection")
                onActivated: {
                    externalModelPopup.returningDraft = {
                        project: Shell.client.openedPath, speaker: externalModelPopup.speakerId,
                        version: externalModelPopup.inspection.detected_version,
                        gpt: externalModelPopup.gptId ? "" : externalModelPopup.gptPath,
                        sovits: externalModelPopup.effectiveSovits
                    }
                    externalModelPopup.close()
                    Shell.showSpeakerPreselection(externalModelPopup.speakerId)
                }
            }
            FxButton { label: I18n.text("flow.models.external.replace"); onActivated: externalSovitsDialog.open() }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: externalModelPopup.inspection.weight_type === "lora" && !externalModelPopup.inspection.mismatch
            Caption { text: I18n.text("flow.models.external.base") }
            Caption {
                Layout.fillWidth: true
                wrapMode: Text.WrapAnywhere
                text: externalModelPopup.basePath || externalModelPopup.inspection.base_path || ""
            }
            FxButton { label: I18n.text("flow.models.external.browse"); onActivated: externalBaseDialog.open() }
        }
        RowLayout {
            Layout.fillWidth: true
            enabled: !Shell.infer.externalModelBusy
            FxButton {
                objectName: "externalModelRestore"
                label: I18n.text("flow.models.external.restore")
                enabled: externalModelPopup.pathsLoaded && !!Shell.infer.externalModel.configured
                onActivated: Shell.infer.restoreExternalModel()
            }
            Item { Layout.fillWidth: true }
            FxButton {
                objectName: "externalModelCancel"
                label: I18n.text("settings.cancel")
                onActivated: externalModelPopup.close()
            }
            PrimaryButton {
                objectName: "externalModelSave"
                label: I18n.text("settings.save")
                enabled: externalModelPopup.pathsLoaded
                         && (externalModelPopup.gptId !== "" || externalModelPopup.gptPath.trim().toLowerCase().endsWith(".ckpt"))
                         && (externalModelPopup.projectPair || !!externalModelPopup.inspection.ready)
                onActivated: Shell.infer.saveExternalModel(externalModelPopup.gptPath, externalModelPopup.effectiveSovits,
                                                          externalModelPopup.gptId, externalModelPopup.sovitsId,
                                                          externalModelPopup.basePath)
            }
        }
      }
    }
}
