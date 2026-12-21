import QtQuick
import QtQuick.Layouts
import QtQuick.Dialogs as NativeDialogs
import Vocalis 1.0

Rectangle {
    id: panel
    objectName: "settingsLocalGsv"
    implicitHeight: content.implicitHeight + 2 * Shell.theme.spaceLg
    color: Shell.theme.surface
    radius: Shell.theme.radiusMd
    border.color: Shell.theme.border

    property bool otherJobBusy: false
    property string draftRoot: ""
    property string draftPython: ""
    property string draftResources: ""
    property bool savingCandidate: false
    readonly property string family: "native"
    readonly property var snapshot: Shell.installer.localGsv
    readonly property var selected: snapshot.families && snapshot.families[family] || ({})
    readonly property var candidate: selected.candidate || ({})
    readonly property var active: selected.active || ({})
    readonly property var report: selected.report || ({})
    readonly property var detection: snapshot.detection || ({})
    readonly property string phase: detection.family === family ? detection.phase || "" : ""
    readonly property bool busy: Shell.installer.localGsvBusy
    readonly property bool hasOpenDialog: rootDialog.visible || pythonDialog.visible || resourcesDialog.visible
    readonly property string savedRoot: candidate.selected_root || candidate.root || ""
    readonly property string savedPython: candidate.selected_python || ""
    readonly property string savedResources: candidate.selected_resources || ""
    readonly property bool dirty: draftRoot.trim() !== savedRoot || draftPython.trim() !== savedPython
                                  || draftResources.trim() !== savedResources
    readonly property bool archive: /\.7z["']?$/i.test(draftRoot.trim())
    readonly property var choices: candidate.choices || []

    function text(key) { return I18n.language !== "" ? I18n.text("tools.local_gsv." + key) : "" }
    function closeDialogs() {
        rootDialog.close()
        pythonDialog.close()
        resourcesDialog.close()
    }
    function saveCandidate(root) {
        savingCandidate = true
        Shell.installer.saveLocalGsvCandidate(family, root, draftPython, draftResources)
    }
    function loadSavedCandidate() {
        draftRoot = savedRoot
        draftPython = savedPython
        draftResources = savedResources
    }
    onSavedRootChanged: draftRoot = savedRoot
    onSavedPythonChanged: draftPython = savedPython
    onSavedResourcesChanged: draftResources = savedResources
    onVisibleChanged: if (visible) Shell.installer.refreshLocalGsv()
    Component.onCompleted: if (visible) Shell.installer.refreshLocalGsv()
    Connections {
        target: Shell.installer
        function onLocalGsvChanged() {
            if (!panel.savingCandidate || panel.busy) return
            panel.savingCandidate = false
            if (Shell.installer.localGsvError === "") panel.loadSavedCandidate()
        }
    }

    NativeDialogs.FolderDialog {
        id: rootDialog
        title: panel.text("root")
        onAccepted: panel.draftRoot = Shell.localPath(selectedFolder)
    }
    NativeDialogs.FileDialog {
        id: pythonDialog
        title: panel.text("python")
        nameFilters: [panel.text("python_filter")]
        onAccepted: panel.draftPython = Shell.localPath(selectedFile)
    }
    NativeDialogs.FolderDialog {
        id: resourcesDialog
        title: panel.text("resources")
        onAccepted: panel.draftResources = Shell.localPath(selectedFolder)
    }

    component Note: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.Wrap
    }
    component Heading: Note {
        color: Shell.theme.text
        font.weight: Font.DemiBold
    }
    component PathSetting: ColumnLayout {
        id: setting
        required property string fieldId
        required property string caption
        required property string value
        property string placeholder: ""
        signal updated(string path)
        signal browse()
        Layout.fillWidth: true
        spacing: Shell.theme.spaceXs
        Note { text: setting.caption }
        RowLayout {
            Layout.fillWidth: true
            FxTextField {
                objectName: setting.fieldId
                Layout.fillWidth: true
                text: setting.value
                Accessible.name: setting.caption
                placeholderText: setting.placeholder
                onTextEdited: setting.updated(text)
            }
            FxButton {
                objectName: setting.fieldId + "Browse"
                label: panel.text("browse")
                Accessible.name: setting.caption
                onActivated: setting.browse()
            }
        }
    }
    component Capability: RowLayout {
        id: capability
        required property string caption
        required property var result
        Layout.fillWidth: true
        spacing: Shell.theme.spaceSm
        Note { Layout.fillWidth: false; text: capability.caption }
        Heading {
            Layout.fillWidth: false
            text: !capability.result ? panel.text("untested")
                  : capability.result.state === "verified" ? "实际可用"
                  : capability.result.state === "failed" ? "运行失败"
                  : capability.result.available ? "已找到，尚未运行" : panel.text("unavailable")
            color: capability.result && capability.result.state === "verified" ? Shell.theme.success : Shell.theme.textSecondary
        }
        Note {
            readonly property string detail: capability.result && capability.result.detail || ""
            text: detail
            visible: text !== ""
            wrapMode: Text.WrapAnywhere
        }
        Item { Layout.fillWidth: true; visible: !capability.result || !capability.result.detail }
    }
    component CapabilitySet: ColumnLayout {
        id: capabilitySet
        required property var results
        Layout.fillWidth: true
        spacing: Shell.theme.spaceXs
        Repeater {
            model: Object.keys(capabilitySet.results)
            delegate: ColumnLayout {
                id: versionGroup
                required property string modelData
                readonly property var stages: capabilitySet.results[modelData] || ({})
                Layout.fillWidth: true
                spacing: Shell.theme.spaceXs
                Heading { text: versionGroup.modelData === "v5dev" ? "V5 Dev" :
                                versionGroup.modelData === "v5turbo" ? "V5 Turbo" :
                                versionGroup.modelData === "v2ProPlus" ? "Pro Plus" : versionGroup.modelData }
                Capability { caption: panel.text("inference"); result: versionGroup.stages.inference }
                Capability { caption: "1A 文本特征"; result: versionGroup.stages.dataset_1a }
                Capability { caption: "1B 音频特征"; result: versionGroup.stages.dataset_1b }
                Capability { caption: "1C 语义 Token"; result: versionGroup.stages.dataset_1c }
                Capability { caption: panel.text("gpt_train"); result: versionGroup.stages.gpt_train }
                Capability { caption: panel.text("sovits_train"); result: versionGroup.stages.sovits_train }
            }
        }
    }

    ColumnLayout {
        id: content
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.margins: Shell.theme.spaceLg
        spacing: Shell.theme.spaceSm
        Note { text: "选择已解压的本地 GPT-SoVITS 目录，检测其中的模型、解释器与任务入口。" }
        PathSetting {
            fieldId: "localGsvRoot"
            caption: panel.text("root")
            value: panel.draftRoot
            enabled: !panel.busy && !panel.otherJobBusy
            onUpdated: function(path) { panel.draftRoot = path }
            onBrowse: rootDialog.open()
        }
        PathSetting {
            fieldId: "localGsvPython"
            caption: panel.text("python")
            value: panel.draftPython
            placeholder: panel.text("python_default")
            enabled: !panel.busy && !panel.otherJobBusy
            onUpdated: function(path) { panel.draftPython = path }
            onBrowse: pythonDialog.open()
        }
        PathSetting {
            fieldId: "localGsvResources"
            caption: panel.text("resources")
            value: panel.draftResources
            visible: savedResources !== ""
            enabled: !panel.busy && !panel.otherJobBusy
            onUpdated: function(path) { panel.draftResources = path }
            onBrowse: resourcesDialog.open()
        }
        Note {
            visible: panel.archive
            text: panel.text("unpack")
            color: Shell.theme.warning
        }
        RowLayout {
            Layout.fillWidth: true
            FxButton {
                objectName: "localGsvSaveCandidate"
                label: panel.text("save")
                enabled: panel.dirty && panel.draftRoot.trim() !== "" && !panel.archive
                         && !panel.busy && !panel.otherJobBusy
                onActivated: panel.saveCandidate(panel.draftRoot)
            }
            PrimaryButton {
                objectName: "localGsvDetect"
                label: panel.text("detect")
                enabled: !panel.dirty && !!panel.candidate.resolved && !!panel.candidate.python
                         && panel.choices.length === 0 && !panel.busy && !panel.otherJobBusy
                onActivated: Shell.installer.detectLocalGsv(panel.family)
            }
            FxButton {
                objectName: "localGsvCancel"
                visible: panel.busy && panel.phase !== ""
                label: panel.text("cancel")
                onActivated: Shell.installer.cancelLocalGsv()
            }
            Item { Layout.fillWidth: true }
        }
        Note {
            objectName: "localGsvRequestError"
            visible: text !== ""
            text: Shell.installer.localGsvError
            color: Shell.theme.danger
        }
        Heading { visible: panel.choices.length > 0; text: panel.text("choose_root") }
        Repeater {
            model: panel.choices
            delegate: RowLayout {
                id: option
                required property string modelData
                Layout.fillWidth: true
                Note { text: option.modelData; wrapMode: Text.WrapAnywhere }
                FxButton {
                    label: panel.text("choose")
                    enabled: !panel.busy && !panel.otherJobBusy
                    onActivated: panel.saveCandidate(option.modelData)
                }
            }
        }
        Heading { visible: !!panel.candidate.resolved; text: panel.text("recognized") }
        Note {
            objectName: "localGsvRecognizedRoot"
            visible: !!panel.candidate.resolved
            text: panel.candidate.root || ""
            wrapMode: Text.WrapAnywhere
        }
        Note {
            visible: !!panel.candidate.resolved
            text: panel.candidate.python || ""
            wrapMode: Text.WrapAnywhere
        }
        Note {
            visible: text !== ""
            text: panel.candidate.detail || ""
            color: Shell.theme.warning
            wrapMode: Text.WrapAnywhere
        }
        Note {
            objectName: "localGsvDetectionStatus"
            visible: text !== ""
            text: {
                if (panel.phase === "") return ""
                return panel.text(panel.phase) + (panel.detection.detail ? " · " + panel.detection.detail : "")
            }
        }
        FxProgressBar {
            Layout.fillWidth: true
            visible: panel.busy && panel.phase !== ""
            indeterminate: visible
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
        Heading { text: panel.text("active") }
        Note {
            objectName: "localGsvActiveRoot"
            text: !panel.snapshot.families ? I18n.text("reference.loading") : panel.active.root || panel.text("no_active")
            wrapMode: Text.WrapAnywhere
        }
        Note { visible: text !== ""; text: panel.active.python || ""; wrapMode: Text.WrapAnywhere }
        Note { visible: text !== ""; text: panel.active.resources || ""; wrapMode: Text.WrapAnywhere }
        Note {
            text: panel.active.entry_versions && panel.active.entry_versions.length
                  ? "此来源声明的模型：" + panel.active.entry_versions.join("、") : ""
            visible: text !== ""
        }
        Capability { visible: !!panel.active.asr_checks; caption: "ASR · Faster Whisper"; result: (panel.active.asr_checks || {}).faster_whisper }
        Capability { visible: !!panel.active.asr_checks; caption: "ASR · FunASR"; result: (panel.active.asr_checks || {}).funasr }
        CapabilitySet { results: panel.active.capabilities || ({}) }
        Heading { visible: !!panel.report.detail; text: panel.text("last_check") }
        Note { visible: text !== ""; text: panel.report.detail || ""; wrapMode: Text.WrapAnywhere }
        CapabilitySet {
            visible: !!panel.report.checks && (!panel.active.root || panel.phase === "failed")
            results: panel.report.checks || ({})
        }
    }
}
