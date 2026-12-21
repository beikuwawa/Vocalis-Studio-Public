import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import Vocalis 1.0

ColumnLayout {
    id: control
    required property var settings
    required property string actionLabel
    property string actionName: ""
    property bool settingsReady: true
    property bool canStart: true
    property bool running: false
    property bool canCancel: running
    property bool reserveProgressSpace: false
    property bool expanded: false
    property bool compactCanvas: false
    property bool actionBelow: false
    property bool deferProbe: false
    property bool optionsRequested: false
    readonly property bool awaitingOptions: deferProbe && !optionsRequested
    property bool languageVisible: true
    property real progress: -1
    property string statusText: ""
    property string errorText: ""
    signal edited(var settings)
    signal startRequested(var settings)
    signal cancelRequested()

    readonly property var directory: Shell.installer.asrModels
    readonly property var models: directory.available_models || []
    readonly property bool datasetSelector: compactCanvas || actionBelow
    readonly property string modelId: String(settings.model_id || directory.selected_model_id || "")
    readonly property var modelEntry: models.find(row => row.id === modelId) || ({})
    readonly property string device: settings.device || "auto"
    readonly property string compute: settings.compute_type || "auto"
    readonly property string language: settings.language || "auto"
    readonly property int gpu: Number(settings.gpu_index || 0)
    readonly property bool showing: visible && !!Window.window && Window.window.visible
    readonly property string probeKey: showing && !awaitingOptions && settingsReady && modelEntry.id && !directory.resolving
            ? JSON.stringify([modelId, gpu, modelEntry.source, modelEntry.model_path, sourceRevision]) : ""
    property int sourceRevision: 0
    property int pending: 0
    property var capabilities: ({})
    property string probeError: ""
    readonly property var devices: capabilities.devices || []
    readonly property string actualDevice: device === "auto" ? (capabilities.auto_device || "") : device
    readonly property var computes: (capabilities.compute_types || {})[actualDevice] || []
    readonly property string actualCompute: compute === "auto"
            ? ((capabilities.preferred_compute || {})[actualDevice] || "") : compute
    readonly property var languages: capabilities.languages || []
    readonly property string unavailable: {
        if (probeError) return probeError
        if (datasetSelector && !directory.catalog && Shell.installer.asrModelsError)
            return Shell.installer.asrModelsError
        if (!settingsReady || directory.resolving || pending || !directory.catalog) return ""
        if (datasetSelector && !modelEntry.id)
            return models.length ? qsTr("原选模型不可用，请重新选择") : qsTr("请配置 ASR 来源或导入组件包")
        if (!modelEntry.id) return modelId ? qsTr("当前 ASR 模型不可用") : qsTr("请先配置 ASR 模型")
        if (!capabilities.model_id) return ""
        const reason = (capabilities.reasons || {})[device === "auto" ? "cpu" : device]
        if (!devices.includes(actualDevice)) return reason || capabilities.detail || qsTr("当前模型不支持所选设备")
        if (!computes.includes(actualCompute)) return qsTr("当前设备不支持此精度，请重新选择")
        if (!languages.includes(language)) return qsTr("当前模型不支持所选识别语言")
        return ""
    }
    Layout.fillWidth: true
    spacing: Shell.theme.spaceSm

    function tr(key) { return I18n.language ? I18n.text(key) : "" }
    function describe(row) {
        if (!row || !row.id) return ""
        return row.label + (row.source ? " · " + tr("asr.models.origin." + row.source) : "")
    }
    function langLabel(code) {
        return ["zh","en","ja","ko","yue","auto"].includes(code) ? tr("flow.asr.lang." + code) : code
    }
    function values(changes) {
        return Object.assign({model_id: settings.model_id || "", language: language, device: device,
                              compute_type: compute, gpu_index: gpu}, changes)
    }
    function requestCaps() {
        capabilities = ({})
        probeError = ""
        pending = probeKey ? Shell.installer.requestAsrCapabilities(modelId, gpu) : 0
    }
    onProbeKeyChanged: requestCaps()
    function ensureDirectory() {
        if (showing && !directory.catalog) Shell.installer.requestAsrModels("state", {})
    }
    onShowingChanged: ensureDirectory()
    Component.onCompleted: ensureDirectory()
    Connections {
        target: Shell.client
        function onToolsEvent(op, payload) {
            if (op === "components.asr.models.changed" && ["installed", "done"].includes(payload.phase))
                ++control.sourceRevision
        }
    }
    Connections {
        target: Shell.installer
        function onAsrCapabilitiesReady(id, data, error) {
            if (id !== control.pending) return
            control.capabilities = data
            control.probeError = error
            control.pending = 0
        }
    }

    component Field: ColumnLayout {
        id: field
        required property string title
        required property var items
        required property var labels
        required property string selected
        property string fallback: ""
        property string controlName: ""
        signal chosen(string value)
        spacing: 3
        Text {
            text: field.title; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption
        }
        FxComboBox {
            objectName: field.controlName
            Layout.preferredHeight: control.compactCanvas ? 30 : implicitHeight
            Layout.fillWidth: true
            model: field.labels
            currentIndex: field.items.indexOf(field.selected)
            label: (currentIndex >= 0 && model[currentIndex]) || field.fallback || field.selected || ""
            accessibleName: field.title
            elideOptions: true
            enabled: field.items.length > 0 && !control.running && control.settingsReady
            onActivated: function(index) { field.chosen(field.items[index]) }
        }
    }

    Keys.onEscapePressed: event => {
        event.accepted = compactCanvas && expanded
        if (event.accepted) {
            expanded = false
            optionsToggle.forceActiveFocus()
        }
    }
    GridLayout {
        Layout.fillWidth: true
        columns: control.compactCanvas || control.actionBelow || width < 370 ? 1 : 2
        columnSpacing: Shell.theme.spaceSm; rowSpacing: 6
        Field {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            title: qsTr("ASR 模型")
            controlName: control.actionName + "Model"
            readonly property bool setupOnly: control.datasetSelector && !!control.directory.catalog
                                              && !control.directory.resolving && !control.models.length
            items: setupOnly ? [""] : control.models.map(row => row.id)
            labels: setupOnly ? [qsTr("配置来源或导入组件包")] : control.models.map(row => control.describe(row))
            selected: control.modelId
            fallback: control.datasetSelector && !control.directory.catalog && Shell.installer.asrModelsError
                      ? qsTr("读取模型列表失败")
                      : control.directory.resolving || !control.directory.catalog ? qsTr("正在定位模型…")
                      : setupOnly ? qsTr("暂无可用模型")
                      : control.datasetSelector ? control.tr("asr.models.no_model")
                      : control.modelId || qsTr("未配置")
            onChosen: function(value) {
                if (setupOnly) {
                    Shell.settings.section = 3
                    Shell.openSettings()
                    return
                }
                if (value !== control.modelId) control.edited(control.values({model_id:value, compute_type:"auto"}))
                control.optionsRequested = true
            }
        }
        RowLayout {
            visible: !control.compactCanvas && !control.actionBelow
            Layout.alignment: Qt.AlignLeft | Qt.AlignBottom
            spacing: 6
            PrimaryButton {
                objectName: control.actionBelow || control.compactCanvas ? "" : control.actionName
                label: control.actionLabel
                enabled: control.canStart && !control.running && control.settingsReady && !!control.modelEntry.id
                         && (control.awaitingOptions || !!control.capabilities.model_id) && !control.pending && !control.unavailable
                onActivated: control.startRequested(control.values({model_id:control.modelId}))
            }
            Item {
                visible: control.canCancel || control.reserveProgressSpace
                implicitWidth: cancelButton.implicitWidth
                implicitHeight: cancelButton.implicitHeight
                FxButton {
                    id: cancelButton
                    anchors.fill: parent
                    visible: control.canCancel
                    label: control.tr("common.cancel")
                    onActivated: control.cancelRequested()
                }
            }
        }
    }

    Flow {
        visible: !control.compactCanvas && !control.actionBelow
        Layout.fillWidth: true; spacing: 6
        FxButton {
            objectName: control.actionName + "Options"
            compact: true
            label: qsTr("识别选项")
            indicator: control.expanded ? "▴" : "▾"
            onActivated: control.expanded = !control.expanded
        }
        Text {
            height: Shell.theme.controlHeightSm
            verticalAlignment: Text.AlignVCenter
            color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption
            text: control.pending ? qsTr("正在检查设备…")
                : [control.langLabel(control.language),
                   control.actualDevice === "cuda" ? "CUDA " + control.gpu : control.actualDevice.toUpperCase(),
                   control.actualCompute].filter(v => !!v).join(" · ")
        }
    }
    FxButton {
        id: optionsToggle
        objectName: control.actionName + "Toggle"
        Layout.fillWidth: true
        visible: control.compactCanvas || control.awaitingOptions
        enabled: (control.compactCanvas && control.expanded) || (!!control.modelEntry.id && control.settingsReady)
        compact: true
        label: control.compactCanvas && control.expanded ? qsTr("收起参数")
              : qsTr("语言与精度") + " · " + control.langLabel(control.language) + " / " + control.compute
        onActivated: {
            control.optionsRequested = true
            if (control.compactCanvas) control.expanded = !control.expanded
        }
    }
    GridLayout {
        visible: control.expanded && !control.awaitingOptions
        Layout.fillWidth: true
        columns: control.compactCanvas ? 2 : Math.max(1, Math.min(4, Math.floor(width / 126)))
        rowSpacing: 6; columnSpacing: 8
        Field {
            visible: control.languageVisible
            Layout.fillWidth: true; Layout.minimumWidth: 0
            title: qsTr("识别语言"); controlName: control.actionName + "Language"
            items: control.languages; labels: items.map(code => control.langLabel(code))
            selected: control.language
            onChosen: function(value) { control.edited(control.values({language:value})) }
        }
        Field {
            Layout.fillWidth: true; Layout.minimumWidth: 0
            visible: !control.compactCanvas
            title: control.tr("flow.asr.field.device"); controlName: control.actionName + "Device"
            items: control.devices.length ? ["auto"].concat(control.devices) : []
            labels: items.map(code => code === "auto" ? control.langLabel(code) : code.toUpperCase())
            selected: control.device
            onChosen: function(value) { control.edited(control.values({device:value, compute_type:"auto"})) }
        }
        Field {
            Layout.fillWidth: true; Layout.minimumWidth: 0
            title: control.tr("flow.asr.field.compute"); controlName: control.actionName + "Compute"
            items: control.computes.length ? ["auto"].concat(control.computes) : []
            labels: items.map(code => code === "auto" ? control.langLabel(code) : code)
            selected: control.compute
            onChosen: function(value) { control.edited(control.values({compute_type:value})) }
        }
        ColumnLayout {
            visible: !control.compactCanvas && control.device !== "cpu"
            Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 3
            Text { text: control.tr("flow.asr.field.gpu"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption }
            FxTextField {
                objectName: control.actionName + "Gpu"
                Layout.fillWidth: true
                enabled: !control.running
                text: String(control.gpu)
                validator: IntValidator { bottom: 0 }
                onEditingFinished: {
                    if (acceptableInput && Number(text) !== control.gpu)
                        control.edited(control.values({gpu_index:Number(text)}))
                    text = Qt.binding(function() { return String(control.gpu) })
                }
            }
        }
    }
    PrimaryButton {
        visible: control.actionBelow
        objectName: control.actionBelow ? control.actionName : ""
        Layout.fillWidth: true
        label: control.running ? qsTr("取消识别") : control.actionLabel
        enabled: control.running ? control.canCancel : control.canStart && control.settingsReady
                 && !!control.modelEntry.id && !control.pending && !control.unavailable
                 && (control.awaitingOptions || !!control.capabilities.model_id)
        onActivated: control.running ? control.cancelRequested() : control.startRequested(control.values({model_id:control.modelId}))
    }
    FxProgressBar {
        objectName: control.actionName + "Progress"
        Layout.fillWidth: true
        visible: control.running || control.reserveProgressSpace
        active: control.running
        indeterminate: control.progress < 0
        from: 0; to: 1; value: Math.max(0, control.progress)
    }
    Text {
        Layout.fillWidth: true; visible: !!text || control.reserveProgressSpace
        Layout.minimumHeight: control.reserveProgressSpace ? Math.ceil(statusMetrics.height) : 0
        maximumLineCount: control.compactCanvas ? 1 : 2147483647
        elide: control.compactCanvas ? Text.ElideRight : Text.ElideNone
        text: control.statusText; textFormat: Text.PlainText; wrapMode: Text.Wrap
        color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption
        FontMetrics { id: statusMetrics; font.pixelSize: Shell.theme.fontCaption }
    }
    Text {
        Layout.fillWidth: true; visible: !!text
        maximumLineCount: control.compactCanvas ? 1 : 2147483647
        elide: control.compactCanvas ? Text.ElideRight : Text.ElideNone
        text: control.errorText || control.unavailable
        textFormat: Text.PlainText; wrapMode: Text.WrapAnywhere
        color: Shell.theme.failure; font.pixelSize: Shell.theme.fontCaption
    }
}
