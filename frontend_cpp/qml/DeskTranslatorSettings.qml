import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs as NativeDialogs
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: card
    objectName: "deskTranslatorSettings"
    property var status: ({})
    property string lastRequest: ""
    property string errorMessage: ""
    property string field: ""
    property var installState: ({})
    property string cancelRequest: ""
    property bool otherJobBusy: false
    readonly property bool installing: ["starting", "running", "cancelling"].includes(installState.phase)
    readonly property bool canChoose: !otherJobBusy && !installing && !lastRequest
    readonly property bool hasOpenDialog: picker.visible
    function closeDialogs() { picker.close() }
    function refresh() {
        if (visible && !lastRequest) lastRequest = Shell.audioDesk.request("audio_desk.speech.component", {})
    }
    function install(path) {
        if (!canChoose) return
        if (!path || !/\.zip$/i.test(path)) { errorMessage = qsTr("请选择一个离线翻译组件 ZIP。"); return }
        const token = Date.now().toString(36) + "-" + Math.random().toString(36).slice(2)
        errorMessage = ""
        installState = {request_id: token, phase: "starting"}
        lastRequest = Shell.audioDesk.request("audio_desk.speech.install", {path:path, request_id:token})
        if (!lastRequest) { errorMessage = qsTr("服务未连接。"); installState = ({}) }
    }
    function cancelInstall() {
        if (!installing || cancelRequest) return
        cancelRequest = Shell.audioDesk.request("audio_desk.speech.cancel",
            {action:"install", request_id:installState.request_id, material_id:""})
    }
    function receiveInstall(state) {
        installState = state
        if (state.phase === "failed") errorMessage = state.detail || qsTr("翻译组件导入失败。")
        if (state.phase === "done") errorMessage = ""
        if (!installing) cancelRequest = ""
    }
    function browse(key) { field = key; picker.open() }
    onVisibleChanged: if (visible) refresh()
    Component.onCompleted: refresh()
    implicitHeight: content.implicitHeight + 28
    color: Shell.theme.surface; border.color: Shell.theme.border; radius: 10
    Connections {
        target: Shell.audioDesk
        function onReplied(op, id, result, error) {
            if (id === card.cancelRequest) {
                if (error || !result.cancelled) {
                    card.errorMessage = error
                    card.cancelRequest = ""
                    card.refresh()
                }
                return
            }
            if (!card.lastRequest || id !== card.lastRequest) return
            card.lastRequest = ""
            card.errorMessage = error
            if (op === "audio_desk.speech.install") {
                if (error) card.installState = ({})
            } else if (!error) {
                card.status = result
                card.receiveInstall(result.install || {})
            }
        }
        function onEvent(op, payload) {
            if (op !== "audio_desk.speech.state" || payload.action !== "install"
                    || payload.request_id !== card.installState.request_id) return
            card.receiveInstall(payload)
            if (payload.phase === "done") card.status = payload.result
        }
    }
    NativeDialogs.FileDialog {
        id: picker
        objectName: "deskTranslatorZip"
        title: card.field === "zip" ? qsTr("选择离线翻译组件 ZIP")
             : card.field === "model" ? "选择 Qwen3-4B GGUF 模型" : "选择 llama.cpp 本地程序"
        nameFilters: card.field === "zip" ? [qsTr("翻译组件 (*.zip)")]
                   : card.field === "model" ? ["GGUF 模型 (*.gguf)"] : ["llama.cpp (llama-completion.exe)"]
        onAccepted: {
            const path = Shell.localPath(selectedFile)
            if (card.field === "zip") card.install(path)
            else if (card.canChoose) card.lastRequest = Shell.audioDesk.request("audio_desk.speech.configure",
                    {field: card.field, path: path})
        }
    }
    DropArea {
        objectName: "deskTranslatorDrop"
        anchors.fill: parent
        keys: ["text/uri-list"]
        enabled: card.canChoose
        onDropped: function(drop) {
            if (!drop.hasUrls) return
            card.install(drop.urls.length === 1 ? Shell.localPath(drop.urls[0]) : "")
            drop.acceptProposedAction()
        }
    }
    ColumnLayout {
        id: content
        anchors.fill: parent; anchors.margins: 14; spacing: 8
        RowLayout {
            Layout.fillWidth: true
            Text { Layout.fillWidth: true; text: "调度台本地翻译"; color: Shell.theme.text; font.pixelSize: 16; font.bold: true }
            FxButton {
                objectName: "deskTranslatorImport"
                label: qsTr("导入离线组件 ZIP"); enabled: card.canChoose
                onActivated: card.browse("zip")
            }
            FxButton {
                objectName: "deskTranslatorCancel"
                label: card.cancelRequest ? qsTr("正在取消…") : qsTr("取消导入")
                visible: card.installing; enabled: !card.cancelRequest
                onActivated: card.cancelInstall()
            }
        }
        Text {
            objectName: "deskTranslatorStatus"
            Layout.fillWidth: true; wrapMode: Text.Wrap; color: Shell.theme.textSecondary
            textFormat: Text.PlainText
            text: card.installing ? (card.installState.stage || qsTr("正在准备导入…"))
                  : card.installState.phase === "cancelled" ? qsTr("已取消导入")
                  : card.status.ready ? qsTr("本地程序和模型已就绪") + (card.status.version ? " · " + card.status.version : "")
                  : card.status.detail || qsTr("导入含 Qwen 模型及 CPU、CUDA 运行环境的组件包，或选择已有本地文件。")
        }
        FxProgressBar {
            Layout.fillWidth: true
            visible: card.installing
            active: visible
            indeterminate: typeof card.installState.ratio !== "number" || card.installState.ratio < 0
            value: indeterminate ? 0 : card.installState.ratio
        }
        Repeater {
            model: ["executable", "model"]
            delegate: RowLayout {
                required property string modelData
                readonly property bool program: modelData === "executable"
                Layout.fillWidth: true
                FxButton { label: program ? "选择 llama.cpp" : "选择本地 GGUF"; enabled: card.canChoose && !card.status.managed; onActivated: card.browse(modelData) }
                Text {
                    Layout.fillWidth: true; color: Shell.theme.textSecondary; elide: Text.ElideMiddle
                    text: (program ? card.status.runtime_found : card.status.model_found)
                          ? card.status[modelData] : (program ? "未找到运行程序" : "未找到模型")
                    ToolTip.text: String(card.status[modelData] || ""); ToolTip.visible: hint.hovered
                    HoverHandler { id: hint }
                }
            }
        }
        Text { Layout.fillWidth: true; visible: text.length > 0; text: card.errorMessage; textFormat: Text.PlainText; color: Shell.theme.failure; wrapMode: Text.WrapAnywhere }
    }
}
