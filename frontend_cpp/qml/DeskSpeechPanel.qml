import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

ColumnLayout {
    id: panel
    property var material
    property var waveEditor
    property var speechState
    signal textEdited(var state, bool apply)
    signal replaceRequested(var action)
    readonly property string materialId: material ? String(material.id || "") : ""
    readonly property string materialVersion: materialId + "/" + (material ? String(material.file_version || "") : "")
    readonly property bool hasSelection: !!waveEditor && waveEditor.selectionEnd > waveEditor.selectionStart
    readonly property bool working: token.length > 0
    property string token: ""
    property string activeMaterial: ""
    property string requestId: ""
    property string componentRequest: ""
    property string settingsRequest: ""
    property string settingsError: ""
    property var asrDefaults: null
    property var asrOverride: null
    property var translator: null
    property string action: ""
    property string submittedText: ""
    property string message: ""
    property string recognizedCandidate: ""
    property string targetLanguage: "ja"
    property string translationDevice: "auto"
    property string actualBackend: ""
    property string fallbackReason: ""
    property string appliedText: ""
    property string translationSource: ""
    property string translationLanguage: ""
    property var rows: []
    property int completed: 0
    property int total: 0
    property int failed: 0
    property string rowError: ""
    property string layoutError: ""
    property bool waitingPlan: false
    readonly property bool translating: working && action === "translate"
    readonly property bool dirty: translation.text !== appliedText
    readonly property bool stale: rows.length > 0 && (translationSource !== original.text || translationLanguage !== targetLanguage)
    readonly property bool canTranslate: !!translator && translator.ready && !!materialId && !!original.text.trim() && !working
    property bool loadingText: false
    property bool initialized: false
    spacing: 8

    function clearTask() {
        token = ""
        requestId = ""
        activeMaterial = ""
        action = ""
        waitingPlan = false
    }
    function cancelTask() {
        if (working)
            Shell.audioDesk.request("audio_desk.speech.cancel", {request_id: token, material_id: activeMaterial})
    }
    function restore() {
        if (!initialized || loadingText) return
        const state = speechState || {}
        loadingText = true
        asrOverride = state.asr_settings || null
        if (original.text !== String(state.original || "")) original.text = String(state.original || "")
        appliedText = String(state.translation || "")
        const draft = state.translation_draft || {}
        const shown = draft.text === undefined ? appliedText : draft.text
        if (translation.text !== shown) translation.text = shown
        translationDevice = state.translation_device === "cpu" ? "cpu" : "auto"
        targetLanguage = ["zh", "en", "ja"].includes(state.language) ? state.language : "ja"
        translationSource = draft.source || ""
        translationLanguage = draft.language || ""
        rows = draft.rows || []
        if (!rows.length && state.translation_layout) {
            const source = original.text.split("\n")
            const target = appliedText.split("\n")
            rows = state.translation_layout.map((prefix, i) => ({
                id: String(i), line_index: i, source: source[i], text: target[i],
                prefix: prefix || "", translate: prefix !== null
            }))
            translationSource = original.text
            translationLanguage = targetLanguage
        }
        inspectEdits()
        loadingText = false
    }
    function publish(apply) {
        if (!initialized || !materialId || loadingText) return
        const state = {original: original.text, translation: appliedText, language: targetLanguage,
                       translation_device: translationDevice}
        if (dirty || failed) {
            state.translation_draft = {text: translation.text, source: translationSource,
                                       language: translationLanguage, rows:rows}
        } else if (rows.length && !stale)
            state.translation_layout = rows.map(row => row.translate ? row.prefix : null)
        if (asrOverride) state.asr_settings = asrOverride
        loadingText = true
        textEdited(state, !!apply)
        loadingText = false
    }
    function inspectEdits() {
        const lines = translation.text.split("\n")
        layoutError = ""
        failed = 0
        rowError = ""
        if (!rows.length) return
        if (rows.length !== lines.length) {
            layoutError = qsTr("请保留原文行数，以便逐行对应。")
            return
        }
        for (let i = 0; i < rows.length; ++i) {
            const row = rows[i]
            if ((!row.translate && lines[i] !== row.source) || !lines[i].startsWith(row.prefix)) {
                layoutError = qsTr("请保留第 %1 行的编号、时间轴或分隔行。").arg(i + 1)
                return
            }
            if (row.translate && lines[i] !== row.text) {
                row.manual = true
                row.text = lines[i]
                row.error = lines[i].slice(row.prefix.length).trim() ? "" : qsTr("译文为空")
            }
            if (row.error) {
                ++failed
                if (!rowError) rowError = qsTr("第 %1 行 · %2").arg(i + 1).arg(row.error)
            }
        }
    }
    function startTranslation(retry) {
        if (!canTranslate) return
        const version = materialVersion
        const run = function() {
            if (version === panel.materialVersion && panel.canTranslate)
                panel.submit("translate", retry ? panel.rows : null)
        }
        if (!retry && translation.text.length) replaceRequested(run)
        else run()
    }
    function runtime(data) {
        if (data.backend) actualBackend = String(data.backend).toUpperCase()
        if (data.reason) fallbackReason = data.reason
    }
    function translationEvent(data) {
        const phase = data.phase
        runtime(data)
        if (phase === "plan") {
            translationSource = submittedText
            translationLanguage = targetLanguage
            rows = data.rows.map(row => Object.assign({}, row))
            total = data.total
            completed = 0
            loadingText = true
            translation.text = rows.map(row => row.text).join("\n")
            loadingText = false
            inspectEdits()
            waitingPlan = false
            message = data.stage || qsTr("正在准备翻译")
        } else if (phase === "row") {
            completed = data.completed
            const i = data.line_index
            const row = rows[i]
            if (!row || row.id !== data.id || row.source !== data.source) return
            row.pending = false
            if (!row.manual && !layoutError && !stale) {
                // Only patch the returned line. Never replace the editable document with result.text.
                let start = 0
                for (let j = 0; j < i; ++j) start += rows[j].text.length + 1
                loadingText = true
                translation.remove(start, start + row.text.length)
                translation.insert(start, data.text)
                loadingText = false
                row.text = data.text
                row.error = data.error
                if (row.error) {
                    ++failed
                    if (!rowError) rowError = qsTr("第 %1 行 · %2").arg(i + 1).arg(row.error)
                }
            } else if (!row.manual) row.error = qsTr("译文未回填，请核对行格式")
            message = qsTr("翻译 %1 / %2").arg(completed).arg(total)
        } else if (["loading", "ready", "running"].includes(phase)) {
            message = data.stage || qsTr("准备翻译")
        } else if (["done", "failed", "cancelled"].includes(phase)) {
            runtime(data.result || {})
            if (phase !== "done" && !waitingPlan && !completed && !rows.some(row => row.manual)) {
                restore()
            } else if (!waitingPlan) {
                for (const row of rows)
                    if (row.pending && !row.manual) row.error = qsTr("此行未完成")
                inspectEdits()
            }
            if (phase === "failed") message = data.detail || qsTr("本地翻译失败")
            else if (phase === "cancelled") message = qsTr("已取消翻译")
            else message = failed ? qsTr("%1 行翻译失败").arg(failed) : qsTr("翻译完成，可编辑后应用")
            clearTask()
            publish()
        }
    }
    function loadOptions() {
        if (!initialized || !visible || !materialId || settingsRequest) return
        settingsError = ""
        settingsRequest = Shell.audioDesk.request("audio_desk.speech.options", {material_id:materialId})
    }
    function submit(kind, settings) {
        if (!materialId || working || (kind === "translate" && !original.text.trim())) return
        const key = Date.now().toString(36) + "-" + Math.random().toString(36).slice(2)
        token = key
        activeMaterial = materialId
        action = kind
        submittedText = original.text
        recognizedCandidate = ""
        message = kind === "translate" ? "正在翻译" : "正在准备识别"
        const p = {material_id: materialId, request_id: key}
        if (kind === "asr") {
            p.settings = settings
            p.operations = waveEditor ? waveEditor.operations : (material.operations || [])
            p.selection = hasSelection ? [waveEditor.selectionStart, waveEditor.selectionEnd] : null
        } else {
            p.text = submittedText
            p.language = targetLanguage
            p.device = translator.managed ? translationDevice : "auto"
            if (settings) p.retry_rows = settings
            waitingPlan = true
            actualBackend = ""
            fallbackReason = ""
            total = 0
            completed = 0
        }
        requestId = Shell.audioDesk.request("audio_desk.speech." + kind, p)
        if (!requestId) { clearTask(); message = "服务未连接，请稍后重试。" }
    }
    onMaterialVersionChanged: {
        cancelTask()
        clearTask()
        recognizedCandidate = ""
        actualBackend = ""
        fallbackReason = ""
        rows = []
        message = ""
        settingsRequest = ""
        settingsError = ""
        asrDefaults = null
        Qt.callLater(restore)
        Qt.callLater(loadOptions)
    }
    onSpeechStateChanged: restore()
    function refreshTranslator() {
        if (initialized && visible) componentRequest = Shell.audioDesk.request("audio_desk.speech.component", {})
    }
    onVisibleChanged: { refreshTranslator(); loadOptions() }
    Component.onCompleted: { initialized = true; restore(); refreshTranslator(); loadOptions() }
    Connections {
        target: Shell.audioDesk
        function onProjectChanged() { panel.cancelTask(); panel.clearTask() }
        function onReplied(op, id, result, error) {
            if (id === panel.settingsRequest) {
                panel.settingsRequest = ""
                panel.settingsError = error
                panel.asrDefaults = error ? null : (result.settings || {})
                return
            }
            if (id === panel.componentRequest || op === "audio_desk.speech.configure") {
                if (!error) panel.translator = result
                else if (id === panel.componentRequest) panel.message = error
                return
            }
            if (id === panel.requestId && error) { panel.clearTask(); panel.message = error }
        }
        function onEvent(op, payload) {
            if (op === "audio_desk.speech.state" && payload.action === "install") {
                if (payload.phase === "done") panel.refreshTranslator()
                return
            }
            if (op !== "audio_desk.speech.state" || !panel.working || panel.token !== payload.request_id
                    || panel.materialId !== payload.material_id) return
            if (panel.translating) { panel.translationEvent(payload); return }
            if (payload.phase === "running") { panel.message = payload.stage || ""; return }
            if (!["done", "failed", "cancelled"].includes(payload.phase)) return
            if (payload.phase === "failed") panel.message = payload.detail || "语言任务失败"
            else if (payload.phase === "cancelled") panel.message = "已取消"
            else {
                const text = String((payload.result || {}).text || "")
                if (original.text.length || original.text !== panel.submittedText) {
                    panel.recognizedCandidate = text
                    panel.message = "新识别结果可替换当前原文"
                } else { original.text = text; panel.message = "识别完成，可校对原文" }
            }
            panel.clearTask()
        }
    }

    RowLayout {
        Layout.fillWidth: true
        Text { text: "音频识别 / 翻译"; color: Shell.theme.text; font.pixelSize: 20; font.bold: true; Layout.fillWidth: true }
    }
    AsrRecognitionControls {
        settings: Object.assign({}, panel.asrDefaults || {}, panel.asrOverride || {})
        settingsReady: !!panel.asrDefaults
        actionName: "deskRecognize"
        actionLabel: panel.hasSelection ? qsTr("识别选区") : qsTr("识别整段")
        running: panel.working && panel.action === "asr"
        canStart: !!panel.materialId && !panel.working
        statusText: panel.action === "asr" ? panel.message : ""
        errorText: panel.settingsError
        onEdited: function(value) { panel.asrOverride = value; panel.publish() }
        onStartRequested: function(value) { panel.submit("asr", value) }
        onCancelRequested: panel.cancelTask()
    }
    RowLayout {
        Layout.fillHeight: true
        Layout.fillWidth: true
        spacing: 12
        ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredWidth: 220
            Text { text: "原文校对"; color: Shell.theme.text; font.bold: true; Layout.preferredHeight: 28; verticalAlignment: Text.AlignVCenter }
            ScrollView {
                Layout.fillWidth: true; Layout.fillHeight: true; clip: true
                TextArea {
                    id: original
                    objectName: "deskSourceText"
                    enabled: !!panel.materialId
                    readOnly: panel.translating
                    textFormat: TextEdit.PlainText
                    color: Shell.theme.text; selectByMouse: true; wrapMode: TextEdit.Wrap
                    placeholderText: "识别后校对，或粘贴中、日、英文本和字幕"
                    onTextChanged: panel.publish()
                    background: Rectangle { color: Shell.theme.surface; border.color: original.activeFocus ? Shell.theme.accent : Shell.theme.border; radius: 6 }
                }
            }
        }
        ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredWidth: 220
            RowLayout {
                Layout.fillWidth: true
                Text { text: "译文"; color: Shell.theme.text; font.bold: true }
                Text {
                    Layout.fillWidth: true; font.pixelSize: Shell.theme.fontCaption; color: Shell.theme.textSecondary
                    text: panel.dirty ? qsTr("待应用") : panel.appliedText ? qsTr("已应用") : ""
                }
                DeskGlassButton {
                    objectName: "deskTranslateApply"
                    label: qsTr("应用译文"); emphasized: enabled; compact: true
                    enabled: !!panel.materialId && !panel.working && panel.dirty && !!translation.text.trim()
                             && !panel.failed && !panel.layoutError && !panel.stale
                    onActivated: {
                        panel.appliedText = translation.text
                        panel.publish(true)
                        panel.message = qsTr("译文已应用到当前素材")
                    }
                }
            }
            ScrollView {
                Layout.fillWidth: true; Layout.fillHeight: true; clip: true
                TextArea {
                    id: translation
                    objectName: "deskTranslatedText"
                    enabled: !!panel.materialId
                    readOnly: panel.waitingPlan
                    selectByMouse: true; color: Shell.theme.text; wrapMode: TextEdit.Wrap
                    textFormat: TextEdit.PlainText
                    placeholderText: "本地译文可编辑，应用后保留在当前素材"
                    onTextChanged: {
                        if (panel.loadingText) return
                        panel.inspectEdits()
                        panel.publish()
                    }
                    background: Rectangle { color: Shell.theme.surface; border.color: Shell.theme.border; radius: 6 }
                }
            }
        }
    }
    Text {
        visible: !!panel.recognizedCandidate
        Layout.fillWidth: true
        text: panel.recognizedCandidate; color: Shell.theme.text; wrapMode: Text.Wrap
        maximumLineCount: 3; elide: Text.ElideRight
    }
    DeskGlassButton {
        visible: !!panel.recognizedCandidate; label: "用新识别结果替换原文"
        onActivated: { original.text = panel.recognizedCandidate; panel.recognizedCandidate = ""; panel.message = "可继续校对原文" }
    }
    Flow {
        Layout.fillWidth: true; spacing: 8
        FxComboBox {
            objectName: "deskTargetLanguage"
            width: 116
            accessibleName: "翻译目标语言"
            enabled: !panel.working
            model: ["中文", "English", "日本語"]
            currentIndex: ["zh", "en", "ja"].indexOf(panel.targetLanguage)
            label: model[currentIndex]
            onActivated: function(index) { panel.targetLanguage = ["zh", "en", "ja"][index]; panel.publish() }
        }
        FxComboBox {
            objectName: "deskTranslationDevice"
            width: 154
            accessibleName: qsTr("翻译设备")
            enabled: !panel.working && !!panel.materialId && !!panel.translator && !!panel.translator.managed
            model: [qsTr("自动 · 优先 CUDA"), "CPU"]
            currentIndex: panel.translationDevice === "cpu" ? 1 : 0
            label: panel.translator && panel.translator.ready && !panel.translator.managed
                   ? qsTr("旧版本地程序") : model[currentIndex]
            onActivated: function(index) { panel.translationDevice = index ? "cpu" : "auto"; panel.publish() }
        }
        FxButton {
            objectName: "deskTranslate"; label: translation.text.length ? qsTr("重新翻译") : qsTr("本地翻译")
            enabled: panel.canTranslate
            onActivated: panel.startTranslation(false)
        }
        FxButton {
            objectName: "deskTranslateCancel"
            label: qsTr("取消"); visible: panel.translating
            onActivated: panel.cancelTask()
        }
        FxButton {
            objectName: "deskTranslateRetry"
            label: qsTr("重试失败行 (%1)").arg(panel.failed)
            visible: panel.failed > 0 && !panel.translating
            enabled: panel.canTranslate && !panel.stale && !panel.layoutError
            onActivated: panel.startTranslation(true)
        }
    }
    FxProgressBar {
        Layout.fillWidth: true
        visible: panel.translating
        active: visible
        indeterminate: !panel.completed || !panel.total
        value: panel.total ? panel.completed / panel.total : 0
    }
    Text {
        visible: !!panel.translator && !panel.translator.ready
        Layout.fillWidth: true; wrapMode: Text.Wrap; color: Shell.theme.textSecondary
        textFormat: Text.PlainText
        text: (panel.translator && panel.translator.detail || qsTr("本地翻译尚未配置。"))
              + qsTr(" 请在设置 → 工具与组件 → 组件安装中导入离线翻译 ZIP。")
    }
    Text {
        objectName: "deskTranslateStatus"
        Layout.fillWidth: true; visible: text.length > 0 && panel.action !== "asr"
        color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.WrapAnywhere; maximumLineCount: 2; elide: Text.ElideRight
        textFormat: Text.PlainText
        text: [panel.message, panel.actualBackend, panel.fallbackReason].filter(value => !!value).join(" · ")
        ToolTip.text: text; ToolTip.visible: statusHint.hovered && truncated
        HoverHandler { id: statusHint }
    }
    Text {
        objectName: "deskTranslateError"
        Layout.fillWidth: true; visible: !!text
        color: Shell.theme.failure; font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.WrapAnywhere; maximumLineCount: 2; elide: Text.ElideRight
        textFormat: Text.PlainText
        text: panel.stale ? qsTr("原文或目标语种已更改，请重新翻译。") : panel.layoutError || panel.rowError
        ToolTip.text: text; ToolTip.visible: errorHint.hovered && truncated
        HoverHandler { id: errorHint }
    }
}
