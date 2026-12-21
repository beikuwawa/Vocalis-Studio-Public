import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

ColumnLayout {
    id: pair
    required property var editor
    required property bool ready
    property string speakerId: Shell.training.currentSpeakerId
    property string version: Shell.training.versionLabel
    readonly property string owner: Shell.client.openedPath + "/" + speakerId + "/" + version
    readonly property var config: {
        const cfg = Shell.infer.externalModel || ({})
        const project = cfg.project || ({})
        return ready && cfg.version === version
               && project.speaker_id === speakerId
               && String(project.path || "").replace(/\\/g, "/").toLowerCase() === Shell.client.openedPath.replace(/\\/g, "/").toLowerCase()
               ? cfg : ({})
    }
    readonly property var inventory: config.trained_candidates || ({})
    property int tab: -1
    readonly property int sourceTab: tab === -1 ? (config.configured ? 1 : 0) : tab
    readonly property bool external: sourceTab === 1
    property var projectChoices: ({})
    property var localChoices: ({})
    readonly property var selection: external ? localChoices : projectChoices
    readonly property bool canConfigure: ready && !!editor && !Shell.infer.externalModelBusy
    property bool fetchInventory: true
    property string requestedOwner: ""
    spacing: 9
    function refresh() {
        if (!fetchInventory || !visible || !ready || !version
                || Shell.infer.externalModelBusy || (editor && editor.visible) || requestedOwner === owner) return
        requestedOwner = owner
        Shell.infer.loadExternalModel(speakerId, version)
    }
    onOwnerChanged: {
        tab = -1
        requestedOwner = ""
        projectChoices = ({})
        localChoices = ({})
        Qt.callLater(refresh)
    }
    onReadyChanged: {
        if (!ready) requestedOwner = ""
        else Qt.callLater(refresh)
    }
    onVisibleChanged: if (visible) Qt.callLater(refresh)
    Component.onCompleted: Qt.callLater(refresh)
    Connections {
        target: pair.editor || null
        enabled: pair.fetchInventory
        function onClosed() { Qt.callLater(pair.refresh) }
    }
    Connections {
        target: Shell.training
        enabled: pair.fetchInventory
        function onTrainedInventoryChanged(speakerId, version) {
            if (speakerId !== pair.speakerId || version !== pair.version) return
            pair.requestedOwner = ""
            Qt.callLater(pair.refresh)
        }
    }
    onInventoryChanged: {
        if (!config.trained_candidates) return
        const kept = Object.assign({}, projectChoices)
        for (const role of ["gpt", "sovits"]) {
            if (kept[role] && !(inventory[role] || []).some(row => row.id === kept[role]))
                delete kept[role]
        }
        projectChoices = kept
    }
    Connections {
        target: Shell.infer
        function onExternalModelChanged() { if (!Shell.infer.externalModelBusy) Qt.callLater(pair.refresh) }
        function onExternalModelCommitted() {
            pair.tab = -1
            pair.requestedOwner = ""
            pair.projectChoices = ({})
            pair.localChoices = ({})
            Qt.callLater(pair.refresh)
        }
    }

    FxSegmented {
        objectName: pair.fetchInventory ? "canvasModelSource" : "customModelSource"
        Layout.fillWidth: true
        stretch: true
        labels: [qsTr("项目训练模型"), qsTr("自提供模型")]
        currentIndex: pair.sourceTab
        onActivated: function(index) { pair.tab = index }
    }
    Repeater {
        model: ["gpt", "sovits"]
        delegate: ColumnLayout {
            id: field
            required property string modelData
            readonly property var rows: (pair.inventory[modelData] || []).filter(
                                        row => (row.origin === "local_gsv") === pair.external)
            readonly property string chosen: pair.selection[modelData] || (pair.external
                ? pair.config[modelData + "_path"] : (pair.config.trained_initial || ({}))[modelData]) || ""
            function fileName(path) { return String(path || "").replace(/\\/g, "/").split("/").pop() }
            spacing: 3
            Layout.fillWidth: true
            Text {
                text: field.modelData === "gpt" ? "GPT" : "SoVITS"
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                FxComboBox {
                    objectName: (pair.fetchInventory ? "canvasModel_" : "customModel_") + field.modelData
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredHeight: 32
                    enabled: pair.canConfigure && model.length > 0
                    elideOptions: true
                    model: field.rows.map(row => pair.editor ? pair.editor.candidateLabel(row) : "")
                           .concat(pair.external ? [qsTr("选择文件…")] : [])
                    currentIndex: field.rows.findIndex(row => field.chosen === (pair.external ? row.path : row.id))
                    label: currentIndex >= 0 ? model[currentIndex]
                           : pair.external && field.chosen ? field.fileName(field.chosen)
                           : !field.rows.length && !pair.external ? qsTr("暂无训练产物") : qsTr("请选择权重")
                    onActivated: function(index) {
                        if (index === field.rows.length) {
                            pair.editor.configure(false, pair.sourceTab, pair.selection, field.modelData)
                            return
                        }
                        const row = field.rows[index]
                        const next = Object.assign({}, pair.selection)
                        next[field.modelData] = pair.external ? row.path : row.id
                        if (pair.external) pair.localChoices = next
                        else pair.projectChoices = next
                    }
                }
                FxButton {
                    objectName: (pair.fetchInventory ? "canvasPath_" : "customPath_") + field.modelData
                    visible: pair.external
                    enabled: pair.canConfigure
                    Layout.preferredWidth: 82
                    Layout.preferredHeight: 32
                    label: qsTr("输入路径")
                    onActivated: pair.editor.configure(false, pair.sourceTab, pair.selection, "", field.modelData)
                }
            }
        }
    }
    FxButton {
        objectName: pair.fetchInventory ? "canvasConfigurePair" : "customConfigurePair"
        Layout.fillWidth: true
        tier: "header"
        label: !pair.version ? qsTr("选择模型版本") : qsTr("配置并确认组合")
        enabled: pair.canConfigure && (!pair.version || pair.external
                 || ((pair.inventory.gpt || []).some(row => row.origin !== "local_gsv")
                     && (pair.inventory.sovits || []).some(row => row.origin !== "local_gsv")))
        onActivated: pair.editor.configure(false, pair.sourceTab, pair.selection)
    }
}
