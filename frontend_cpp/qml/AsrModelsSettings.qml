import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs as NativeDialogs
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: page
    objectName: "settingsAsrModels"
    implicitHeight: body.implicitHeight + 2 * Shell.theme.spaceLg
    color: Shell.theme.surface
    radius: Shell.theme.radiusMd
    border.color: Shell.theme.border

    property bool componentBusy: false
    readonly property var snapshot: Shell.installer.asrModels
    readonly property var catalog: snapshot.catalog || []
    readonly property var available: snapshot.available_models || []
    readonly property var missing: snapshot.missing_models || []
    readonly property var qwenPackage: (Shell.installer.asrRuntime.packages || {}).qwen_asr || ({})
    readonly property var qwenVariants: qwenPackage.variants || ({})
    readonly property var importRows: {
        const rows = []
        const whisper = (Shell.installer.asrRuntime.packages || {}).faster_whisper || ({})
        const variants = whisper.variants || ({})
        const whisperModel = catalog.find(entry => entry.id === "native:faster_whisper")
        for (const entry of missing) {
            if (entry.engine !== "faster_whisper") rows.push(entry)
        }
        if (whisperModel && (!whisperModel.usable || whisper.installed || cacheResult.status === "missing")) {
            for (const variant of ["cpu", "cuda"]) {
                if (!variants[variant]) rows.push({id: "faster_whisper:" + variant, engine: "faster_whisper",
                    label: "Faster Whisper " + variant.toUpperCase() + " · large-v3", variant: variant,
                    detail: qsTr("导入包含 large-v3 权重和 %1 运行环境的完整组件包。").arg(variant.toUpperCase())})
            }
        }
        if (qwenPackage.installed && !!qwenVariants.cpu !== !!qwenVariants.cuda
                && !missing.some(entry => entry.engine === "qwen_asr")) {
            const other = qwenVariants.cuda ? "CPU" : "CUDA"
            rows.push({id: "package:qwen_asr", engine: "qwen_asr", label: "Qwen ASR · " + other,
                       variant: other.toLowerCase(), detail: qsTr("可导入 %1 完整组件包，与已装运行环境并存。").arg(other)})
        }
        return rows
    }
    readonly property bool locating: !snapshot.catalog || snapshot.resolving === true
    readonly property var selected: locating ? ({}) : catalog.find(row => row.id === snapshot.selected_model_id) || ({})
    readonly property bool inspecting: snapshot.resolving === true || Shell.installer.asrModelsBusy
    readonly property bool hasGsv: !!snapshot.gsv_root
    readonly property bool importPanelVisible: importPanel.visible || cachePrompt.visible
    readonly property bool hasOpenDialog: zipFile.visible || cacheFolder.visible || importPanelVisible
    readonly property var cacheResult: snapshot.gsv_cache || ({})
    property string pendingCacheCheck: ""
    property bool showPath: false

    function tr(key) { return I18n.language ? I18n.text("asr.models." + key) : "" }
    function closeDialogs() {
        if (cacheFolder.visible) cacheFolder.close()
        else if (zipFile.visible) zipFile.close()
        else if (cachePrompt.visible) cachePrompt.close()
        else importPanel.close()
    }
    function refresh() {
        Shell.installer.requestAsrModels("state", {})
        Shell.installer.refreshAsrRuntime()
    }
    function inspect() { Shell.installer.requestAsrModels("inspect", {}) }
    function locateWhisper() {
        pendingCacheCheck = String(Date.now())
        Shell.installer.requestAsrModels("inspect", {whisper_cache: true, request_id: pendingCacheCheck})
    }
    onCacheResultChanged: {
        if (!pendingCacheCheck || cacheResult.request_id !== pendingCacheCheck) return
        if (!["found", "missing", "failed"].includes(cacheResult.status)) return
        pendingCacheCheck = ""
        if (visible && enabled && cacheResult.status === "missing") {
            cachePrompt.open()
        }
    }
    function describe(row) {
        return row.source ? row.label + " · " + tr("origin." + row.source) : (row.label || "")
    }
    onVisibleChanged: {
        if (visible) refresh()
        else pendingCacheCheck = ""
    }
    Component.onCompleted: if (visible) refresh()

    component Note: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
    }

    ColumnLayout {
        id: body
        anchors { top: parent.top; left: parent.left; right: parent.right; margins: Shell.theme.spaceLg }
        spacing: Shell.theme.spaceSm
        Text { text: page.tr("title"); color: Shell.theme.text; font.pixelSize: Shell.theme.fontSubtitle; font.weight: Font.DemiBold }
        Note { text: page.tr("global_note") }
        RowLayout {
            Layout.fillWidth: true
            FxComboBox {
                objectName: "asrGlobalModel"
                Layout.fillWidth: true
                Layout.maximumWidth: 500
                elideOptions: true
                model: page.available.map(row => page.describe(row))
                currentIndex: page.available.findIndex(row => row.id === page.snapshot.selected_model_id)
                label: page.locating ? page.tr("locating") : page.describe(page.selected) || page.tr("no_model")
                accessibleName: page.tr("title")
                enabled: page.available.length > 0 && !page.inspecting && !page.componentBusy
                onActivated: function(index) { Shell.installer.requestAsrModels("select", {model_id: page.available[index].id}) }
            }
            Note {
                Layout.fillWidth: false
                text: page.selected.runtime_failure ? qsTr("识别运行环境加载失败") :
                      page.selected.state ? page.tr("state." + page.selected.state) : ""
                color: page.selected.state === "failed" ? Shell.theme.failure : page.selected.state === "ready" ? Shell.theme.success : Shell.theme.textSecondary
            }
        }
        Note {
            visible: !!page.selected.detail && (!page.selected.usable || page.selected.state === "failed")
            text: page.selected.detail || ""
        }
        Note {
            readonly property var install: Shell.installer.asrInstalls.qwen_asr || ({})
            visible: !page.inspecting && !page.componentBusy
                     && page.catalog.some(row => row.engine === "qwen_asr" && !row.usable)
            text: install.phase === "failed" ? qsTr("Qwen3-ASR 安装失败 · %1").arg(install.error || install.message || "")
                  : page.qwenPackage.installed ? qsTr("Qwen3-ASR 已安装但暂不可用，请重新检测。")
                  : qsTr("Qwen3-ASR 是可选组件，尚未安装。请通过「%1」导入 CPU 或 CUDA 完整包。").arg(page.tr("custom"))
            color: install.phase === "failed" ? Shell.theme.failure : Shell.theme.textSecondary
        }
        FxButton {
            compact: true
            visible: !!page.selected.model_path
            label: page.tr("path_details")
            indicator: page.showPath ? "▴" : "▾"
            onActivated: page.showPath = !page.showPath
        }
        Note { visible: page.showPath && !!text; text: page.selected.model_path || ""; wrapMode: Text.WrapAnywhere }
        Note {
            visible: (page.showPath || page.selected.runtime_failure === true) && !!page.selected.runtime_path
            text: qsTr("识别解释器：%1").arg(page.selected.runtime_path || "")
            wrapMode: Text.WrapAnywhere
        }
        Flow {
            Layout.fillWidth: true
            spacing: 8
            FxButton { objectName: "asrRecheck"; label: page.tr("inspect"); enabled: !page.inspecting && !page.componentBusy; onActivated: page.inspect() }
            FxButton { objectName: "asrUseHfCache"; label: page.tr("cache"); enabled: page.hasGsv && !page.inspecting && !page.componentBusy; onActivated: page.locateWhisper() }
            FxButton {
                objectName: "asrLocateHfFolder"
                visible: page.hasGsv && (page.snapshot.manual_cache_allowed === true || page.showPath)
                enabled: !page.inspecting && !page.componentBusy
                label: qsTr("手动指定 HF 缓存")
                onActivated: cacheFolder.open()
            }
            FxButton { objectName: "asrImportCustomModel"; label: page.tr("custom"); enabled: !page.componentBusy && !page.locating; onActivated: importPanel.open() }
        }
        Note { visible: !page.hasGsv && !page.inspecting; text: page.tr("select_gsv_first") }
        Note {
            visible: page.hasGsv && !!text
            text: page.cacheResult.status === "failed" ? page.cacheResult.detail || ""
                  : page.cacheResult.status === "found" && page.selected.id !== "native:faster_whisper"
                    ? "Faster Whisper large-v3 · " + page.tr("origin." + page.cacheResult.source) : ""
        }
        Note {
            readonly property var whisper: page.catalog.find(row => row.id === "native:faster_whisper") || ({})
            visible: page.snapshot.manual_cache_allowed === true && whisper.id !== page.selected.id && !!whisper.detail
            text: qsTr("GSV 自动定位：%1").arg(whisper.detail || "")
        }
        Note {
            readonly property string detail: Shell.installer.asrModelsError
            visible: !!detail && detail !== page.cacheResult.detail
            text: detail
            color: Shell.theme.failure
        }
    }

    NativeDialogs.FolderDialog {
        id: cacheFolder
        title: qsTr("选择 large-v3 的 HF 缓存或本地快照")
        onAccepted: Shell.installer.requestAsrModels("cache", {path: Shell.localPath(selectedFolder)})
    }
    NativeDialogs.FileDialog {
        id: zipFile
        title: page.tr("choose_zip")
        nameFilters: [I18n.text("tools.packages.zip_filter")]
        onAccepted: importPanel.install(Shell.localPath(selectedFile))
    }
    component ModelPanel: Popup {
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(570, parent.width - 32)
        height: Math.min(parent.height - 32, contentItem.implicitHeight + padding * 2)
        padding: Shell.theme.spaceLg
        modal: true
        dim: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        Overlay.modal: Rectangle { color: "#30382c23" }
        background: Rectangle { color: Shell.theme.surface; border.color: Shell.theme.border; radius: Shell.theme.radiusMd }
        enter: Transition {
            ParallelAnimation {
                NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Shell.theme.animationsEnabled ? Shell.theme.durationBase : 0 }
                NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: Shell.theme.animationsEnabled ? Shell.theme.durationBase : 0; easing.type: Easing.OutCubic }
            }
        }
        exit: Transition { NumberAnimation { property: "opacity"; to: 0; duration: Shell.theme.animationsEnabled ? Shell.theme.durationExitFast : 0 } }
    }

    ModelPanel {
        id: cachePrompt
        objectName: "asrMissingWhisperCacheDialog"
        readonly property var whisperPackage: page.importRows.find(row => row.engine === "faster_whisper")
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            Text {
                Layout.fillWidth: true
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                color: Shell.theme.text
                wrapMode: Text.Wrap
                text: qsTr("未找到 GSV 的 Faster Whisper large-v3 本地模型或 HF 缓存。")
            }
            Flow {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                FxButton {
                    objectName: "asrMissingCacheImport"
                    visible: !!cachePrompt.whisperPackage
                    label: qsTr("导入组件包")
                    onActivated: {
                        cachePrompt.close()
                        importPanel.selectedPackageId = cachePrompt.whisperPackage.id
                        importPanel.open()
                    }
                }
                FxButton { objectName: "asrMissingCacheDismiss"; label: Shell.settings.labelCancel; onActivated: cachePrompt.close() }
            }
        }
    }

    ModelPanel {
        id: importPanel
        objectName: "asrCustomModelDialog"

        property string selectedPackageId: ""
        property string submitted: ""
        property string inputError: ""
        readonly property var row: page.importRows.find(entry => entry.id === selectedPackageId) || page.importRows[0] || ({})
        readonly property string resultEngine: submitted || row.engine || ""
        readonly property var installState: Shell.installer.asrInstalls[resultEngine] || ({})
        readonly property bool installing: installState.phase === "starting" || installState.phase === "running"
        function install(path) {
            if (!row.engine || page.componentBusy || page.inspecting) return
            if (!path || !path.toLowerCase().endsWith(".zip")) {
                inputError = page.tr("one_zip")
                return
            }
            inputError = ""
            submitted = row.engine
            Shell.installer.importAsrModelPackage(row.engine, path, row.variant || "")
        }
        onOpened: {
            selectedPackageId = row.id || ""
            inputError = ""
            if (!installing) submitted = ""
        }
        contentItem: ColumnLayout {
            id: popupBody
            spacing: Shell.theme.spaceMd
            RowLayout {
                Layout.fillWidth: true
                Text { Layout.fillWidth: true; text: page.tr("custom"); font.pixelSize: Shell.theme.fontSubtitle; font.weight: Font.DemiBold; color: Shell.theme.text }
                FxButton { compact: true; label: I18n.text("lyrics.selection.close"); onActivated: importPanel.close() }
            }
            Note { visible: !page.importRows.length; text: page.inspecting ? page.tr("locating") : page.tr("all_available") }
            FxComboBox {
                objectName: "asrPackageEngine"
                visible: page.importRows.length > 0
                Layout.fillWidth: true
                elideOptions: true
                model: page.importRows.map(entry => entry.label)
                currentIndex: page.importRows.findIndex(entry => entry.id === importPanel.row.id)
                label: importPanel.row.label || ""
                accessibleName: page.tr("title")
                enabled: !page.componentBusy && !page.inspecting
                onActivated: function(index) { importPanel.selectedPackageId = page.importRows[index].id; importPanel.inputError = ""; importPanel.submitted = "" }
            }
            Note { visible: !!text && !importPanel.installState.error; text: importPanel.row.detail || ""; maximumLineCount: 4; elide: Text.ElideRight }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 122
                visible: !!importPanel.row.engine
                radius: Shell.theme.radiusMd
                color: drop.containsDrag ? Shell.theme.tint : Shell.theme.bg
                border.color: drop.containsDrag ? Shell.theme.accent : Shell.theme.border
                ColumnLayout {
                    anchors.centerIn: parent
                    spacing: 8
                    Note { text: page.tr("drop_zip"); horizontalAlignment: Text.AlignHCenter }
                    FxButton { Layout.alignment: Qt.AlignHCenter; label: page.tr("choose_zip"); enabled: !page.componentBusy && !page.inspecting; onActivated: zipFile.open() }
                }
                DropArea {
                    id: drop
                    objectName: "asrCompleteZipDrop"
                    anchors.fill: parent
                    keys: ["text/uri-list"]
                    enabled: !page.componentBusy && !page.inspecting
                    onDropped: function(event) {
                        if (!event.hasUrls) return
                        importPanel.install(event.urls.length === 1 ? Shell.localPath(event.urls[0]) : "")
                        event.accept(Qt.CopyAction)
                    }
                }
            }
            Note {
                visible: !!text
                objectName: "asrPackageInstallResult"
                color: importPanel.inputError || importPanel.installState.phase === "failed" ? Shell.theme.failure : Shell.theme.textSecondary
                text: {
                    if (importPanel.inputError) return importPanel.inputError
                    const state = importPanel.installState
                    if (state.phase === "failed") return state.error
                    if (state.phase === "done") {
                        const model = page.catalog.find(entry => entry.engine === importPanel.resultEngine)
                        return (model ? model.label + " · " : "") + I18n.text("tools.speaker_similarity.installed")
                    }
                    if (state.phase === "cancelled") return I18n.text("tools.speaker_similarity.cancelled")
                    return importPanel.installing ? (state.message || I18n.text("asr.runtime.preparing")) : ""
                }
            }
            FxProgressBar { Layout.fillWidth: true; visible: importPanel.installing; indeterminate: visible }
            FxButton { visible: importPanel.installing; label: Shell.settings.labelCancel; onActivated: Shell.installer.cancel() }
        }
    }
}
