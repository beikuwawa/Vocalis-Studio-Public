import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: page
    color: Shell.theme.bg
    property string canvasStep: ""
    readonly property bool formattingInCanvas: canvasStep === "format" && Shell.training.selectedTaskActive
                                                && Shell.training.selectedTaskRawKind.startsWith("dataset_")
    readonly property int stage: canvasStep ? (canvasStep === "format" ? 1 : 2)
                                           : (Shell.page === 2 ? 1 : 2)
    readonly property bool lora: ["v3", "v4", "v5dev", "v5turbo"].indexOf(Shell.training.profileVersion) >= 0
    readonly property string trainer: canvasStep || (trainingSelector.currentIndex === 1 ? "gpt" : "sovits")
    readonly property string trainingKind: trainer + "_train"
    readonly property bool selectedTraining: Shell.training.selectedTaskRawKind === trainingKind
                                             && Shell.training.selectedTaskId === lossChart(trainingKind).task_id
    readonly property bool trainingActive: !!lossChart(trainingKind).active
    readonly property bool lossPageActive: visible && stage === 2
    readonly property string trainingTaskId: lossChart(trainingKind).task_id || ""
    property bool followingLoss: false
    function followVisibleTraining() {
        if (followingLoss === lossPageActive) return
        followingLoss = lossPageActive
        Shell.training.setLossVisible(followingLoss)
        if (followingLoss) Shell.training.showStageTask(trainer)
    }
    onTrainingTaskIdChanged: if (lossPageActive && trainingTaskId) Qt.callLater(function() {
        if (page.lossPageActive) Shell.training.showStageTask(page.trainer)
    })
    onLossPageActiveChanged: followVisibleTraining()
    Component.onCompleted: followVisibleTraining()
    Component.onDestruction: {
        if (followingLoss) Shell.training.setLossVisible(false)
    }
    TrainingProgressPanel {
        id: taskProgress
        objectName: "trainingProgressPanel"
        controller: Shell.training
        parent: Shell.training.selectedTaskRawKind.indexOf("dataset_") === 0 ? datasetProgressSlot
              : Shell.training.lossTaskKind === "gpt_train" ? gptLossSlot : sovitsLossSlot
        width: parent.width
        visible: page.stage === 1 && Shell.training.selectedTaskRawKind.indexOf("dataset_") === 0
              || page.stage === 2 && Shell.training.lossTaskKind !== ""
    }
    function t(key) { return I18n.text(key) }
    component Caption: Text {
        textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.Wrap; Layout.fillWidth: true
    }
    // 卡片按设计层规格：40px 标题行 + 1px 分隔线 + 14/12 内边距 + 单层投影
    component Card: Rectangle {
        id: cardRoot
        default property alias body: contents.data
        property string title: ""
        Layout.fillWidth: true
        implicitHeight: cardColumn.implicitHeight
        color: Shell.theme.surface
        radius: Shell.theme.radiusLg
        border.width: 1
        border.color: Shell.theme.border
        CardShadow { anchors.fill: parent; cornerRadius: cardRoot.radius }
        ColumnLayout {
            id: cardColumn
            x: 0; y: 0; width: parent.width
            spacing: 0
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: cardRoot.title !== "" ? 40 : 0
                visible: cardRoot.title !== ""
                Text {
                    x: 14
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.max(0, cardRoot.width - 28)
                    text: cardRoot.title
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontCaption
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    color: Shell.theme.border
                }
            }
            ColumnLayout {
                id: contents
                Layout.fillWidth: true
                Layout.leftMargin: 16
                Layout.rightMargin: 16
                Layout.topMargin: 12
                Layout.bottomMargin: 12
                spacing: 12
            }
        }
    }
    component Choice: ColumnLayout {
        id: choice
        property string caption
        property var options: []
        property int selected: 0
        signal chosen(int index)
        Layout.fillWidth: true; spacing: 7
        Caption { visible: text !== ""; text: choice.caption }
        FxComboBox { Layout.fillWidth: true; model: choice.options; currentIndex: choice.selected; label: choice.options[choice.selected] || ""; onActivated: function(index) { choice.chosen(index) } }
    }
    component ProfileFields: GridLayout {
        id: fields
        property var keys: []
        property bool inRail: false
        columns: inRail || width < 620 ? 1 : 2
        columnSpacing: 16; rowSpacing: inRail ? 9 : 16; Layout.fillWidth: true
        Repeater {
            model: fields.keys
            delegate: GridLayout {
                required property string modelData
                columns: fields.inRail ? 2 : 1; rowSpacing: 6; columnSpacing: 10
                property var field: Shell.training.profileRows.find(function(row) { return row.key === modelData }) || ({})
                property int fieldRow: field.row === undefined ? -1 : field.row
                property string fieldKey: field.key || ""
                property string fieldLabel: field.label || ""
                property string fieldValue: field.value || ""
                property int fieldKind: field.kind || 0
                visible: fieldRow >= 0
                Layout.fillWidth: true; Layout.columnSpan: fieldKind === 3 ? fields.columns : 1
                Caption {
                    visible: fieldKind !== 3; text: fieldLabel
                    Layout.minimumWidth: 0
                }
                FxTextField {
                    objectName: fields.inRail && visible ? "trainingParam_" + fieldKey : ""
                    Layout.fillWidth: !fields.inRail; Layout.preferredWidth: fields.inRail ? 120 : -1
                    visible: fieldKind !== 3 && fieldKey !== "gpt_precision"
                    readOnly: fieldKey.indexOf("gpu_") === 0
                    text: fieldValue
                    placeholderText: fieldKey === "batch_sovits" || fieldKey === "batch_gpt" ? page.t("training.batch_auto") : ""
                    onTextEdited: Shell.training.setProfileText(fieldRow, text)
                    onEditingFinished: if (text !== fieldValue) text = Qt.binding(function() { return fieldValue })
                    ToolTip.visible: hovered && contentWidth > width - leftPadding - rightPadding
                    ToolTip.text: text
                }
                Choice {
                    visible: fieldKey === "gpt_precision"
                    enabled: Shell.training.deviceIndex !== 1
                    Layout.fillWidth: !fields.inRail; Layout.preferredWidth: fields.inRail ? 120 : -1
                    options: ["BF16", "FP32"]; selected: enabled && fieldValue === "bf16-mixed" ? 0 : 1
                    onChosen: function(i) { Shell.training.setProfileText(fieldRow, i === 0 ? "bf16-mixed" : "32") }
                }
                RowLayout {
                    id: booleanRow
                    Layout.columnSpan: fields.inRail ? 2 : 1; Layout.fillWidth: true
                    readonly property bool controlledByWeightMode: !!Shell.training.weightPolicy.mode && (fieldKey === "sovits_save_weights" || fieldKey === "gpt_save_weights")
                    visible: fieldKind === 3
                    HoverHandler { id: policyHover }
                    ToolTip.visible: booleanRow.controlledByWeightMode && policyHover.hovered
                    ToolTip.text: Shell.training.weightPolicySummary(fieldKey === "gpt_save_weights" ? "gpt_train" : "sovits_train")
                    FxSwitch {
                        checked: fieldValue === "1" && !(fieldKey === "is_half" && Shell.training.deviceIndex === 1)
                        enabled: !booleanRow.controlledByWeightMode && !(fieldKey === "is_half" && Shell.training.deviceIndex === 1)
                        onToggled: Shell.training.toggleProfile(fieldRow)
                    }
                    Caption { text: fieldLabel }
                }
            }
        }
    }
    // 设计层组件
    component StatePill: Rectangle {
        id: pill
        property string text: ""
        property string state: "wait"
        implicitWidth: pillRow.implicitWidth + 18
        implicitHeight: 20
        radius: 10
        color: pill.state === "done" ? "#eef5ef"
             : pill.state === "run" ? Shell.theme.tint
             : pill.state === "bad" ? Shell.theme.failureTint
             : Shell.theme.surfaceAlt
        border.width: 1
        border.color: pill.state === "done" ? "#cfe2d3"
                    : pill.state === "run" ? Shell.theme.stageSelected
                    : pill.state === "bad" ? Shell.theme.failureBorder
                    : Shell.theme.border
        RowLayout {
            id: pillRow
            anchors.centerIn: parent
            spacing: 5
            Rectangle {
                Layout.preferredWidth: 5
                Layout.preferredHeight: 5
                radius: 2.5
                color: pill.state === "done" ? Shell.theme.success
                     : pill.state === "run" ? Shell.theme.accent
                     : pill.state === "bad" ? Shell.theme.failure
                     : Shell.theme.textSecondary
            }
            Text {
                text: pill.text
                textFormat: Text.PlainText
                color: pill.state === "done" ? Shell.theme.success
                     : pill.state === "run" ? Shell.theme.accentText
                     : pill.state === "bad" ? Shell.theme.failure
                     : Shell.theme.textSecondary
                font.pixelSize: 10
                font.weight: Font.DemiBold
            }
        }
    }

    // 进程卡
    component ProcCard: Rectangle {
        id: proc
        property string code: ""
        property string title: ""
        property string state: "pending"
        property string meta: ""
        property real progress: 0
        Layout.fillWidth: true
        implicitHeight: procBody.implicitHeight + 24
        radius: Shell.theme.radiusLg
        border.width: 1
        border.color: proc.state === "failed" ? Shell.theme.failureBorder
                    : proc.state === "running" ? Shell.theme.stageSelected
                    : Shell.theme.border
        color: proc.state === "running" || proc.state === "failed" ? Shell.theme.surface
             : proc.state === "queued" || proc.state === "pending" ? Shell.theme.surfaceAlt
             : Shell.theme.surface
        gradient: proc.state === "running" ? runningGradient : null
        Gradient {
            id: runningGradient
            orientation: Gradient.Vertical
            GradientStop { position: 0.0; color: Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g, Shell.theme.accent.b, 0.04) }
            GradientStop { position: 1.0; color: Shell.theme.surface }
        }
        ColumnLayout {
            id: procBody
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 14
            anchors.topMargin: 12
            anchors.bottomMargin: 12
            spacing: 7
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Text {
                    text: proc.code
                    textFormat: Text.PlainText
                    color: Shell.theme.textDisabled
                    font.pixelSize: 11
                    font.family: "Consolas"
                    font.weight: Font.Bold
                }
                Text {
                    Layout.fillWidth: true
                    text: proc.title
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 13
                    font.weight: Font.Bold
                    elide: Text.ElideRight
                }
                StatePill {
                    text: page.procPillText(proc.state, proc.progress)
                    state: proc.state === "done" ? "done"
                         : proc.state === "running" ? "run"
                         : proc.state === "failed" ? "bad" : "wait"
                }
            }
            Text {
                Layout.fillWidth: true
                text: proc.meta
                textFormat: Text.PlainText
                color: proc.state === "failed" ? Shell.theme.failure : Shell.theme.textSecondary
                font.pixelSize: 11
                font.family: "Consolas"
                elide: Text.ElideRight
            }
            // 卡被拉高到稿的 ~90 高时，进度条贴底（未被拉高时占 0，不改变格式化阶段卡高）
            Item { Layout.fillWidth: true; Layout.fillHeight: true }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 4
                radius: 2
                color: Shell.theme.surfaceAlt
                Rectangle {
                    width: Math.max(0, Math.min(1, proc.progress)) * parent.width
                    height: parent.height
                    radius: 2
                    color: proc.state === "done" ? Shell.theme.success
                         : proc.state === "failed" ? Shell.theme.failure
                         : Shell.theme.accent
                }
            }
        }
    }

    // 11px 文本链：稿右栏/卡头的小动作入口（不做按钮底片，视觉不抢主按钮）
    component TextLink: Item {
        id: link
        property string text: ""
        property color tone: Shell.theme.accentText
        signal activated()
        implicitWidth: linkLabel.implicitWidth
        implicitHeight: 18
        opacity: link.enabled ? 1 : 0.45
        Text {
            id: linkLabel
            anchors.verticalCenter: parent.verticalCenter
            text: link.text
            textFormat: Text.PlainText
            color: link.enabled && linkHover.hovered ? Shell.theme.accent : link.tone
            font.pixelSize: 11
            font.weight: Font.DemiBold
        }
        HoverHandler { id: linkHover }
        MouseArea {
            anchors.fill: parent
            enabled: link.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: link.activated()
        }
    }

    // 格式化日志卡： +
    component FormatLogCard: Rectangle {
        id: logCard
        property var lines: []
        property bool showSettingsLink: false
        readonly property int shown: Math.min(18, lines.length)
        signal settingsRequested()
        Layout.fillWidth: true
        Layout.fillHeight: true
        radius: Shell.theme.radiusLg
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border
        clip: true
        CardShadow { anchors.fill: parent; cornerRadius: logCard.radius }
        ColumnLayout {
            anchors.fill: parent
            spacing: 0
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                Text {
                    x: 14
                    anchors.verticalCenter: parent.verticalCenter
                    text: page.t("flow.dataset.log")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontCaption
                    font.weight: Font.DemiBold
                }
                RowLayout {
                    anchors.right: parent.right
                    anchors.rightMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 12
                    Text {
                        visible: logCard.showSettingsLink
                        text: page.t("training.format.settings") + "  ›"
                        textFormat: Text.PlainText
                        color: logSettingsHover.hovered ? Shell.theme.accent : Shell.theme.accentText
                        font.pixelSize: 11
                        HoverHandler { id: logSettingsHover }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: logCard.settingsRequested()
                        }
                    }
                    Text {
                        text: I18n.text("training.log.recent", { count: logCard.shown })
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: 11
                        font.family: "Consolas"
                    }
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    color: Shell.theme.border
                }
            }
            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                color: Shell.theme.surfaceAlt
                ScrollView {
                    id: formatLogScroll
                    anchors.fill: parent
                    anchors.margins: 12
                    contentWidth: availableWidth
                    clip: true
                    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                    Text {
                        width: formatLogScroll.availableWidth
                        text: logCard.lines.length > 0
                              ? logCard.lines.slice(Math.max(0, logCard.lines.length - logCard.shown)).join("\n")
                              : page.t("training.log.empty")
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: 11
                        font.family: "Consolas"
                        lineHeight: 1.9
                        wrapMode: Text.WrapAnywhere
                    }
                }
            }
        }
    }

    // 页面级派生状态（只读，不新增后端接口）
    readonly property var lossCharts: Shell.training.lossCharts || ({})
    readonly property var dsStages: Shell.training.selectedTaskRawKind.indexOf("dataset_") === 0
                                     ? (Shell.training.progressSnapshot.stages || []) : []

    function pct(value) { return Math.round(Math.max(0, Math.min(1, Number(value) || 0)) * 100) }
    function profileValue(key) {
        const rows = Shell.training.profileRows || []
        const row = rows.find(function(candidate) { return candidate.key === key })
        return row ? row.value : ""
    }
    function baseName(path) {
        const parts = String(path || "").replace(/\\/g, "/").split("/")
        return parts.length > 0 ? parts[parts.length - 1] : ""
    }

    function lossChart(kind) { return page.lossCharts[kind] || ({}) }
    function kindTotal(kind) { return Number(page.lossChart(kind).total_epochs) || 0 }
    function kindCompleted(kind) {
        const chart = page.lossChart(kind)
        return Number((chart.progress_info || {}).completed_epochs ?? chart.completed_epochs) || 0
    }
    function kindProgress(kind) {
        const progress = page.lossChart(kind).progress_info
        if (progress && typeof progress.fraction === "number") return progress.fraction
        const total = page.kindTotal(kind)
        return total > 0 ? Math.min(1, page.kindCompleted(kind) / total) : 0
    }
    function kindState(kind) {
        const chart = page.lossChart(kind)
        const status = String(chart.status || "")
        if (status === "succeeded") return chart.validated ? "done" : "unverified"
        if (status === "failed" || status === "interrupted") return "failed"
        if (status === "queued" || status === "preflighting") return "queued"
        if (status === "running" || status === "cancelling" || chart.active === true) return "running"
        return "pending"
    }
    function kindMeta(kind) {
        const chart = page.lossChart(kind)
        const status = String(chart.status || "")
        const total = page.kindTotal(kind)
        const done = page.kindCompleted(kind)
        if (!status) return page.t("training.stage.waiting")
        if (chart.active && chart.stage === "verify_weights") return qsTr("正在验证导出权重") + " · " + done + " / " + total
        if (status === "failed") return chart.error || chart.placeholder || I18n.text("training.task.status.failed")
        // 状态徽章已表达「已完成」，这里只补轮次，避免「已完成 · 已完成 7/8 轮」重复
        if (status === "succeeded") return total > 0
                ? I18n.text("training.progress.epochs", { completed: done, total: total })
                : I18n.text("training.task.status.succeeded")
        return I18n.text("training.task.status." + status)
               + (total > 0 ? " · " + I18n.text("training.progress.epochs", { completed: done, total: total }) : "")
    }
    function procPillText(state, progress) {
        if (state === "unverified") return qsTr("未验证")
        if (state === "done") return page.t("flow.state.done")
        if (state === "running" && page.formattingInCanvas) return qsTr("进行中")
        if (state === "running") return I18n.text("training.stage.running_pct", { percent: page.pct(progress) })
        if (state === "failed") return page.t("flow.state.failed")
        if (state === "queued") return page.t("training.task.status.queued")
        return page.t("training.stage.waiting")
    }

    readonly property var currentWeights: Shell.training.weightsSnapshot[trainingKind] || ({})
    readonly property var weightRows: (currentWeights.rows || [])
        .filter(row => row.exists && (currentWeights.mode === "legacy" || row.planned))
        .sort((a, b) => a.epoch - b.epoch)
    readonly property string basePath: profileValue(trainer === "gpt" ? "pretrained_gpt" : "pretrained_g")

    // 1A/1B/1C 子阶段：以 manifest 的 validated 为准
    function stageValidated(key) {
        return key === "1a" ? Shell.dataset.step1aValidated
             : key === "1b" ? Shell.dataset.step1bValidated : Shell.dataset.step1cValidated
    }
    function stageCount(key) {
        return Number(key === "1a" ? Shell.dataset.step1aCount
                     : key === "1b" ? Shell.dataset.step1bCount : Shell.dataset.step1cCount) || 0
    }
    function stagePrevValidated(key) {
        return key === "1a" ? true
             : key === "1b" ? Shell.dataset.step1aValidated : Shell.dataset.step1bValidated
    }
    function stagePipelineState(key) {
        // 当前任务的回执优先于上一次保留的已验证产物。
        const current = page.canvasStep === "format" &&
                (Shell.training.selectedTaskRawKind === "dataset_all" || Shell.training.selectedTaskRawKind === "dataset_" + key)
        if (!current && page.stageValidated(key)) return "done"
        for (var i = 0; i < page.dsStages.length; ++i) {
            var row = page.dsStages[i]
            if (!row || row.key !== key) continue
            const state = String(row.state || "")
            if (state === "done") return "done"
            if (state === "running") return "running"
            if (state === "failed" || state === "cancelled" || state === "interrupted") return "failed"
        }
        if (current && page.formattingInCanvas) return "pending"
        if (page.stageValidated(key)) return "done"
        if (Shell.dataset.taskActive && page.stagePrevValidated(key)) {
            return Shell.dataset.taskProgress > 0 ? "running" : "queued"
        }
        return "pending"
    }
    function stageArtifactNames(key) {
        return key === "1a" ? "2-name2text · 3-bert"
             : key === "1b" ? "4-cnhubert · 5-wav32k · 7-sv_cn"
             : "6-name2semantic"
    }
    function stageMetaText(key) {
        const state = page.stagePipelineState(key)
        const names = page.stageArtifactNames(key)
        if (state === "done") {
            return names + " · " + I18n.text("training.stage.artifacts_count", { count: page.stageCount(key) })
        }
        if (state === "running") {
            if (page.formattingInCanvas) return names
            return names + " · " + I18n.text("training.stage.running_pct", { percent: page.pct(Shell.dataset.taskProgress) })
        }
        if (state === "queued") return names + " · " + I18n.text("training.task.status.queued")
        if (state === "failed") return names + " · " + I18n.text("training.task.status.failed")
        return names + " · " + page.t("training.stage.waiting")
    }
    function stageProgressValue(key) {
        const state = page.stagePipelineState(key)
        if (state === "done") return 1
        if (state === "running") return Math.max(0, Math.min(1, Shell.dataset.taskProgress))
        return 0
    }

    // 页头状态 pill：真实任务状态，不装饰
    function currentStagePill() {
        if (page.stage === 1) {
            if (page.formattingInCanvas) return { text: qsTr("格式化中"), state: "run" }
            if (Shell.dataset.taskActive) return { text: I18n.text("training.stage.running_pct", { percent: page.pct(Shell.dataset.taskProgress) }), state: "run" }
            if (page.stageValidated("1a") && page.stageValidated("1b") && page.stageValidated("1c"))
                return { text: page.t("flow.state.done"), state: "done" }
            if (Shell.dataset.ready) return { text: page.t("flow.state.done"), state: "done" }
            if (Shell.dataset.errorLabel !== "") return { text: page.t("flow.state.failed"), state: "bad" }
            return { text: page.t("flow.state.pending"), state: "wait" }
        }
        // 训练页和下方轮次共用所选训练任务的回执，格式化也可取消，但不属于训练。
        const state = page.kindState(page.trainingKind)
        if (state === "pending" && (Shell.dataset.taskActive ||
                (Shell.training.selectedTaskActive && Shell.training.selectedTaskRawKind.startsWith("dataset_"))))
            return { text: qsTr("待开始 · 格式化中"), state: "wait" }
        return { text: page.procPillText(state, page.kindProgress(page.trainingKind)),
                 state: state === "done" ? "done" : state === "running" ? "run" : state === "failed" ? "bad" : "wait" }
    }

    // 页头标题
    function stageTitle() {
        return page.stage === 1 ? page.t("training.format_title") : page.t("training.page_title")
    }

    // 格式化保留原页头动作，训练使用参数栏下方的单一提交入口。
    function headerPrimaryEnabled() {
        if (Shell.trainingWorkflowSaving || Shell.training.busy) return false
        return Shell.dataset.canFormat && !formattingInCanvas
    }

    // 格式化设置（既有表单/六联检的落点）
    Popup {
        id: formatSettingsPopup
        objectName: "trainingFormatSettingsPopup"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(620, parent ? parent.width - 40 : 620)
        height: Math.min(parent ? parent.height - 48 : 620, 560)
        modal: true
        dim: true
        focus: true
        padding: 0
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: 0
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 46
                Text {
                    x: 18
                    anchors.verticalCenter: parent.verticalCenter
                    text: page.t("training.format.settings")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontSubtitle
                    font.weight: Font.DemiBold
                }
                FxButton {
                    anchors.right: parent.right
                    anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    compact: true
                    label: page.t("common.cancel")
                    onActivated: formatSettingsPopup.close()
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    color: Shell.theme.border
                }
            }
            ScrollView {
                id: formatSettingsScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                ScrollBar.vertical: VScrollBar {}
                ColumnLayout {
                    width: formatSettingsScroll.availableWidth - 36
                    x: 18
                    y: 12
                    spacing: 12
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Text {
                            text: page.t("training.speaker")
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: 11
                        }
                        FxComboBox {
                            objectName: "trainingSpeakerSelectorFormat"
                            visible: !page.canvasStep
                            Layout.preferredWidth: 180
                            model: Shell.training.speakerLabels
                            currentIndex: Shell.training.speakerIndex
                            label: currentIndex >= 0 && currentIndex < (model ? model.length : 0)
                                   ? String(model[currentIndex]) : ""
                            accessibleName: page.t("training.speaker")
                            onActivated: function(index) { Shell.training.selectSpeaker(index) }
                        }
                        Text {
                            Layout.fillWidth: true
                            text: page.t("training.version") + " · " + Shell.training.versionLabel
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: 11
                            elide: Text.ElideRight
                        }
                    }
                    Caption { text: page.t("training.draft_experiment") }
                    FxTextField { Layout.fillWidth: true; text: Shell.training.draftExperiment; readOnly: true }
                    Choice {
                        caption: page.t("training.public_device")
                        options: Shell.training.deviceOptions
                        selected: Shell.training.deviceIndex
                        onChosen: function(index) { Shell.training.selectDevice(index) }
                    }
                    Caption { text: Shell.training.deviceText }
                    FxButton { label: page.t("training.device_refresh"); onActivated: Shell.training.refreshDevice() }
                    ProfileFields {
                        keys: page.lora ? ["pretrained_g", "pretrained_gpt", "bert_path", "ssl_path"]
                                        : ["pretrained_g", "pretrained_d", "pretrained_gpt", "bert_path", "ssl_path"]
                    }
                    ProfileFields { keys: ["gpu_1a", "gpu_1b", "gpu_1c", "gpu_sovits", "gpu_gpt"] }
                    TextEdit {
                        Layout.fillWidth: true
                        visible: !!Shell.dataset.datasetPath
                        text: (Shell.dataset.datasetPathLabel !== Shell.dataset.datasetId
                               ? "D-" + Shell.dataset.datasetPathLabel + "  ·  " : "") + Shell.dataset.datasetId
                        color: Shell.theme.textSecondary
                        font.pixelSize: 13; wrapMode: TextEdit.Wrap
                        readOnly: true; selectByMouse: true; textFormat: TextEdit.PlainText
                    }
                    Choice {
                        caption: page.t("training.dataset_choice")
                        options: Shell.training.datasetOptions
                        selected: Shell.training.datasetIndex
                        onChosen: function(index) { Shell.training.selectDataset(index) }
                    }
                    Caption { text: Shell.dataset.errorLabel; visible: text !== ""; color: Shell.theme.failure }
                    Caption { text: page.t("training.group_check") }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 8
                        Repeater {
                            model: ["dataset_all", "dataset_1a", "dataset_1b", "dataset_1c"]
                            delegate: FxButton {
                                required property string modelData
                                label: page.t("training.check.kind." + modelData)
                                enabled: !page.formattingInCanvas && !Shell.trainingWorkflowSaving && !Shell.training.busy
                                onActivated: Shell.saveTrainingWorkflow(modelData)
                            }
                        }
                    }
                    Caption { text: Shell.training.gateText; visible: text !== "" }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Shell.theme.border
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.margins: 12
                spacing: 8
                FxButton {
                    label: page.t("flow.dataset.run")
                    enabled: Shell.dataset.canFormat && !page.formattingInCanvas
                    onActivated: {
                        Shell.saveTrainingWorkflow("dataset_all")
                        formatSettingsPopup.close()
                    }
                }
                Item { Layout.fillWidth: true }
                PrimaryButton {
                    label: page.t("common.cancel")
                    onActivated: formatSettingsPopup.close()
                }
            }
        }
    }

    // 任务/日志弹层
    Popup {
        id: tasksPopup
        objectName: "trainingTasksPopup"
        onClosed: if (page.visible && page.stage === 2) Shell.training.showStageTask(page.trainer)
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(560, parent ? parent.width - 40 : 560)
        height: Math.min(parent ? parent.height - 48 : 620, 520)
        modal: true
        dim: true
        focus: true
        padding: 0
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: 0
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 46
                Text {
                    x: 18
                    anchors.verticalCenter: parent.verticalCenter
                    text: page.t("training.tasks_logs")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontSubtitle
                    font.weight: Font.DemiBold
                }
                FxButton {
                    anchors.right: parent.right
                    anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    compact: true
                    id: dismissTasks
                    label: page.t("common.cancel")
                    onActivated: tasksPopup.close()
                }
                FxButton {
                    id: retryTaskButton
                    objectName: "trainingRetryButton"
                    anchors.right: dismissTasks.left
                    anchors.rightMargin: 8
                    anchors.verticalCenter: parent.verticalCenter
                    compact: true
                    visible: Shell.training.canRetry && (Shell.training.selectedTaskRawKind.endsWith("_train")
                                                        || Shell.training.selectedTaskRawKind === "dataset_1c")
                    enabled: !Shell.training.busy && !Shell.trainingWorkflowSaving
                    label: page.t("training.retry")
                    onActivated: Shell.training.retrySelected()
                }
                FxButton {
                    objectName: "trainingReverifyButton"
                    anchors.right: retryTaskButton.visible ? retryTaskButton.left : dismissTasks.left
                    anchors.rightMargin: 8
                    anchors.verticalCenter: parent.verticalCenter
                    compact: true
                    visible: Shell.training.canReverify
                    enabled: !Shell.training.busy && !Shell.trainingWorkflowSaving
                    label: page.t("training.reverify")
                    onActivated: Shell.training.reverifySelected()
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    color: Shell.theme.border
                }
            }
            ScrollView {
                id: tasksPopupScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                ScrollBar.vertical: VScrollBar {}
                ColumnLayout {
                    width: tasksPopupScroll.availableWidth - 36
                    x: 18
                    y: 12
                    spacing: 10
                    ListView {
                        Layout.fillWidth: true
                        Layout.preferredHeight: Shell.training.tasks.count ? Math.min(140, Shell.training.tasks.count * 28) : 0
                        visible: Shell.training.tasks.count > 0
                        clip: true
                        model: Shell.training.tasks
                        delegate: FxButton {
                            required property int index
                            required property string kindLabel
                            required property string statusLabel
                            width: ListView.view.width
                            compact: true
                            label: kindLabel + " · " + statusLabel
                            onActivated: Shell.training.selectTask(index)
                        }
                    }
                    TextEdit {
                        Layout.fillWidth: true
                        visible: Shell.training.selectedTaskId.length > 0
                        text: (Shell.training.progressSnapshot.display_id ? Shell.training.progressSnapshot.display_id + "  ·  " : "")
                              + Shell.training.selectedTaskId
                        color: Shell.theme.textSecondary
                        font.pixelSize: 13; wrapMode: TextEdit.Wrap
                        readOnly: true; selectByMouse: true; textFormat: TextEdit.PlainText
                    }
                    Caption { text: Shell.training.tasks.count ? Shell.training.selectedTaskStatus : Shell.training.statusLabel || page.t("training.no_tasks") }
                    Caption {
                        text: [Shell.training.selectedTaskKind, Shell.training.detailStage, Shell.training.deviceText,
                               Shell.training.selectedTaskProgressLabel].filter(function(value) { return value }).join("\n")
                        visible: text.length > 0
                    }
                    Caption { text: Shell.training.detailError; visible: text.length > 0 }
                    Caption { text: page.t("training.outputs") + ": " + Shell.training.detailOutputCount }
                    Rectangle {
                        objectName: "trainingLogArea"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 200
                        color: Shell.theme.surfaceAlt
                        radius: Shell.theme.radiusMd
                        border.width: 1
                        border.color: Shell.theme.border
                        ScrollView {
                            anchors.fill: parent
                            anchors.margins: 10
                            clip: true
                            contentWidth: availableWidth
                            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                            Text {
                                width: parent ? parent.width : 0
                                text: Shell.training.detailLogTail.length > 0
                                      ? Shell.training.detailLogTail.join("\n")
                                      : page.t("training.log.empty")
                                textFormat: Text.PlainText
                                wrapMode: Text.WrapAnywhere
                                color: Shell.theme.textSecondary
                                font.pixelSize: 11
                                font.family: "Consolas"
                                lineHeight: 1.55
                            }
                        }
                    }
                    GridLayout {
                        objectName: "trainingTaskActions"
                        Layout.fillWidth: true
                        columns: 2
                        uniformCellWidths: true
                        columnSpacing: 8
                        rowSpacing: 8
                        FxButton { Layout.fillWidth: true; label: page.t("training.cancel"); enabled: Shell.training.canCancel; onActivated: Shell.training.cancelSelected() }
                        FxButton { Layout.fillWidth: true; label: page.t("training.resume"); enabled: Shell.training.canResume; onActivated: Shell.training.resumeSelected() }
                        FxButton { Layout.fillWidth: true; label: page.t("training.task_folder"); enabled: Shell.training.detailFolder !== ""; onActivated: Shell.openLocalPath(Shell.training.detailFolder) }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Shell.theme.border
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.margins: 12
                spacing: 8
                Item { Layout.fillWidth: true }
                PrimaryButton { label: page.t("common.cancel"); onActivated: tasksPopup.close() }
            }
        }
    }

    // 权重视图弹层（手选保留模式的选择 UI；右栏只留稿的权重行）
    Popup {
        id: weightsPopup
        objectName: "trainingWeightsPopup"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(640, parent ? parent.width - 40 : 640)
        height: Math.min(parent ? parent.height - 48 : 620, 560)
        modal: true
        dim: true
        focus: true
        padding: 0
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: 0
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 46
                Text {
                    x: 18
                    anchors.verticalCenter: parent.verticalCenter
                    text: page.t("training.weights.view")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontSubtitle
                    font.weight: Font.DemiBold
                }
                FxButton {
                    anchors.right: parent.right
                    anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    compact: true
                    label: page.t("common.cancel")
                    onActivated: weightsPopup.close()
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    color: Shell.theme.border
                }
            }
            ScrollView {
                id: weightsPopupScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                ScrollBar.vertical: VScrollBar {}
                ColumnLayout {
                    width: weightsPopupScroll.availableWidth - 36
                    x: 18
                    y: 12
                    spacing: 12
                    TrainingWeightCandidates {
                        Layout.fillWidth: true
                        controller: Shell.training
                        kind: page.trainingKind
                        plannedRows: page.weightRows
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Shell.theme.border
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.margins: 12
                spacing: 8
                Item { Layout.fillWidth: true }
                PrimaryButton { label: page.t("common.cancel"); onActivated: weightsPopup.close() }
            }
        }
    }

    // Loss 曲线弹层
    Popup {
        id: trainingLossPopup
        objectName: "trainingLossPopup"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(1000, parent ? parent.width - 40 : 1000)
        height: Math.min(parent ? parent.height - 40 : 940, 940)
        modal: true
        dim: true
        focus: true
        padding: 0
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: 0
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 46
                Text {
                    x: 18
                    anchors.verticalCenter: parent.verticalCenter
                    text: page.t("training.log.training") + " · " + page.t("training.loss.title")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontSubtitle
                    font.weight: Font.DemiBold
                }
                FxButton {
                    anchors.right: parent.right
                    anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    compact: true
                    label: qsTr("关闭")
                    onActivated: trainingLossPopup.close()
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    color: Shell.theme.border
                }
            }
            ScrollView {
                id: trainingLossScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                ScrollBar.vertical: VScrollBar {}
                ColumnLayout {
                    width: trainingLossScroll.availableWidth - 36
                    x: 18
                    y: 12
                    spacing: 12
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Text {
                            text: "s1"
                            textFormat: Text.PlainText
                            color: Shell.theme.textDisabled
                            font.pixelSize: 10
                            font.family: "Consolas"
                            font.weight: Font.Bold
                        }
                        Text {
                            text: page.t("training.task.kind.sovits_train")
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: 13
                            font.weight: Font.Bold
                        }
                        StatePill {
                            text: page.procPillText(page.kindState("sovits_train"), page.kindProgress("sovits_train"))
                            state: page.kindState("sovits_train") === "done" ? "done"
                                 : page.kindState("sovits_train") === "running" ? "run"
                                 : page.kindState("sovits_train") === "failed" ? "bad" : "wait"
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: page.kindMeta("sovits_train")
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: 11
                            font.family: "Consolas"
                        }
                    }
                    TrainingLossPanel {
                        objectName: "sovitsLossPanel"
                        modelName: "SoVITS"
                        showTitle: false
                        snapshot: Shell.training.lossCharts.sovits_train || ({})
                        Layout.fillWidth: true
                    }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Text {
                            text: "s2"
                            textFormat: Text.PlainText
                            color: Shell.theme.textDisabled
                            font.pixelSize: 10
                            font.family: "Consolas"
                            font.weight: Font.Bold
                        }
                        Text {
                            text: page.t("training.task.kind.gpt_train")
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: 13
                            font.weight: Font.Bold
                        }
                        StatePill {
                            text: page.procPillText(page.kindState("gpt_train"), page.kindProgress("gpt_train"))
                            state: page.kindState("gpt_train") === "done" ? "done"
                                 : page.kindState("gpt_train") === "running" ? "run"
                                 : page.kindState("gpt_train") === "failed" ? "bad" : "wait"
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: page.kindMeta("gpt_train")
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: 11
                            font.family: "Consolas"
                        }
                    }
                    TrainingLossPanel {
                        objectName: "gptLossPanel"
                        modelName: "GPT"
                        showTitle: false
                        snapshot: Shell.training.lossCharts.gpt_train || ({})
                        Layout.fillWidth: true
                    }
                }
            }
        }
    }

    // 主布局
    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: 28
        anchors.rightMargin: 28
        anchors.topMargin: 20
        anchors.bottomMargin: 16
        spacing: 14
        enabled: !Shell.trainingWorkflowSaving

        // 工作流条：← 工作流 | 标题 15/700 | 状态 pill | 右动作
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 12
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Text {
                    visible: !page.canvasStep
                    objectName: "patchTrainingBack"
                    text: "← " + (Shell.client.patchProject ? qsTr("语音包更新") : page.t("training.back_workflow"))
                    textFormat: Text.PlainText
                    color: backHover.hovered ? Shell.theme.accent : Shell.theme.textSecondary
                    font.pixelSize: 12
                    font.weight: Font.DemiBold
                    Layout.alignment: Qt.AlignVCenter
                    HoverHandler { id: backHover }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: Shell.showProjectOverview()
                    }
                }
                Rectangle {
                    visible: !page.canvasStep
                    Layout.alignment: Qt.AlignVCenter
                    Layout.preferredWidth: 1
                    Layout.preferredHeight: 13
                    color: Shell.theme.border
                }
                Text {
                    text: page.stageTitle()
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 15
                    font.weight: Font.Bold
                    Layout.alignment: Qt.AlignVCenter
                }
                StatePill {
                    objectName: "trainingStageStatus"
                    text: page.currentStagePill().text
                    state: page.currentStagePill().state
                    Layout.alignment: Qt.AlignVCenter
                }
                TextEdit {
                    objectName: "trainingRunIdentifier"
                    readonly property bool dataStage: page.stage === 1
                    readonly property string fullId: dataStage ? (Shell.dataset.datasetPath ? Shell.dataset.datasetId : "")
                                                             : page.selectedTraining ? Shell.training.selectedTaskId : ""
                    readonly property string shortId: dataStage ? (Shell.dataset.datasetPathLabel !== fullId
                                                              ? "D-" + Shell.dataset.datasetPathLabel : "")
                                                               : Shell.training.progressSnapshot.display_id || ""
                    visible: !!fullId
                    text: (shortId ? shortId + "  ·  " : "") + fullId
                    color: Shell.theme.textSecondary; font.pixelSize: 12
                    wrapMode: TextEdit.Wrap; readOnly: true; selectByMouse: true; textFormat: TextEdit.PlainText
                    Layout.preferredWidth: Math.min(346, implicitWidth)
                    Layout.minimumWidth: 0
                }
                Item { Layout.fillWidth: true }
                PrimaryButton {
                    objectName: "trainingStartAll"
                    visible: page.stage !== 2
                    tier: "header"
                    label: page.t("training.start_all")
                    enabled: page.headerPrimaryEnabled()
                    Layout.alignment: Qt.AlignVCenter
                    onActivated: Shell.saveTrainingWorkflow("dataset_all")
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Shell.theme.border
            }
        }

        FailureBar {
            Layout.fillWidth: true
            visible: Shell.training.errorLabel !== "" || Shell.dataset.errorLabel !== "" || Shell.workspaceError !== ""
            readonly property string firstError: Shell.workspaceError !== "" ? Shell.workspaceError
                                               : Shell.training.errorLabel !== "" ? Shell.training.errorLabel
                                               : Shell.dataset.errorLabel
            text: firstError
        }

        // 阶段 2：格式化 1a·1b·1c
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: page.stage === 1
            spacing: 14
            RowLayout {
                Layout.fillWidth: true
                spacing: 12
                ProcCard {
                    code: "1A"
                    title: page.t("training.stage.text_split")
                    state: page.stagePipelineState("1a")
                    meta: page.stageMetaText("1a")
                    progress: page.stageProgressValue("1a")
                }
                ProcCard {
                    code: "1B"
                    title: page.t("training.stage.audio")
                    state: page.stagePipelineState("1b")
                    meta: page.stageMetaText("1b")
                    progress: page.stageProgressValue("1b")
                }
                ProcCard {
                    code: "1C"
                    title: page.t("training.stage.semantic")
                    state: page.stagePipelineState("1c")
                    meta: page.stageMetaText("1c")
                    progress: page.stageProgressValue("1c")
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 16
                FormatLogCard {
                    lines: Shell.dataset.logLines
                    showSettingsLink: true
                    Layout.preferredWidth: 1
                    Layout.minimumWidth: 320
                    onSettingsRequested: formatSettingsPopup.open()
                }
                ColumnLayout {
                    Layout.preferredWidth: 280
                    Layout.minimumWidth: 280
                    Layout.maximumWidth: 280
                    Layout.fillHeight: true
                    spacing: 12
                    FxCard {
                        Layout.fillWidth: true
                        title: page.t("training.outputs")
                        meta: Shell.dataset.version
                        // 真实产物分组数随数据集变化，卡内限高滚动，不把右栏撑爆
                        ScrollView {
                            id: artifactScroll
                            Layout.fillWidth: true
                            Layout.preferredHeight: Math.min(8, Math.max(1, Shell.dataset.artifacts.count)) * 24
                            contentWidth: availableWidth
                            clip: true
                            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                            ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                            ColumnLayout {
                                width: artifactScroll.availableWidth - 10
                                spacing: 6
                                Repeater {
                                    model: Shell.dataset.artifacts
                                    delegate: RowLayout {
                                        required property string nameLabel
                                        required property string countLabel
                                        required property string sizeLabel
                                        Layout.fillWidth: true
                                        spacing: 8
                                        Text {
                                            Layout.fillWidth: true
                                            text: nameLabel
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: 11
                                            font.family: "Consolas"
                                            elide: Text.ElideMiddle
                                        }
                                        Text {
                                            text: countLabel
                                            textFormat: Text.PlainText
                                            color: Shell.theme.text
                                            font.pixelSize: 11
                                            font.family: "Consolas"
                                        }
                                        Text {
                                            text: sizeLabel
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textDisabled
                                            font.pixelSize: 11
                                            font.family: "Consolas"
                                        }
                                    }
                                }
                            }
                        }
                        Caption {
                            text: page.t("training.artifacts.note")
                            visible: Shell.dataset.artifacts.count > 0
                        }
                        Caption {
                            text: page.t("flow.dataset.no_artifacts")
                            visible: Shell.dataset.artifacts.count === 0
                        }
                    }
                    // 断言锚点：trainingProgressPanel 的 dataset 落点（仅选中 dataset
                    Item {
                        id: datasetProgressSlot
                        Layout.fillWidth: true
                        Layout.preferredHeight: visible ? taskProgress.implicitHeight : 0
                        visible: page.stage === 1 && Shell.training.selectedTaskRawKind.indexOf("dataset_") === 0
                    }
                    Item { Layout.fillWidth: true; Layout.fillHeight: true }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        FxButton {
                            objectName: "trainingFormatStop"
                            Layout.fillWidth: true
                            elideLabel: true
                            label: page.t("training.action.stop")
                            // 停止只作用于「当前选中的 dataset 任务」：控制台按任务取消，不跨任务猜目标（串行队列一次只跑一个）
                            enabled: Shell.training.canCancel && Shell.training.selectedTaskRawKind.indexOf("dataset_") === 0
                            onActivated: Shell.training.cancelSelected()
                        }
                        FxButton {
                            objectName: "trainingFormatRestart"
                            Layout.fillWidth: true
                            elideLabel: true
                            label: page.t("training.action.restart")
                            enabled: Shell.dataset.canFormat && !page.formattingInCanvas
                            onActivated: Shell.saveTrainingWorkflow("dataset_all")
                        }
                    }
                }
            }
        }

        // 阶段 3：模型训练
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: page.stage === 2
            spacing: 12

            // 顶部两张阶段卡（稿：等宽并排、间距 12、高约 90；960 窄窗上下堆叠）
            GridLayout {
                Layout.fillWidth: true
                columns: page.width >= 1100 ? 2 : 1
                columnSpacing: 12
                rowSpacing: 12
                ProcCard {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 90
                    code: "s1"
                    title: page.t("training.task.kind.sovits_train")
                    state: page.kindState("sovits_train")
                    meta: page.kindMeta("sovits_train")
                    progress: page.kindProgress("sovits_train")
                }
                ProcCard {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 90
                    code: "s2"
                    title: page.t("training.task.kind.gpt_train")
                    state: page.kindState("gpt_train")
                    meta: page.kindMeta("gpt_train")
                    progress: page.kindProgress("gpt_train")
                }
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 16

                // 主体：训练日志卡（稿：真实后端 mono 日志；无大号数字/无并排图表）
                Rectangle {
                    id: trainingLogCard
                    objectName: "trainingLogCard"
                    Layout.minimumWidth: 250
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    radius: Shell.theme.radiusLg
                    color: Shell.theme.surface
                    border.width: 1
                    border.color: Shell.theme.border
                    clip: true
                    CardShadow { anchors.fill: parent; cornerRadius: trainingLogCard.radius }
                    ColumnLayout {
                        anchors.fill: parent
                        spacing: 0
                        Item {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 40
                            Text {
                                x: 14
                                anchors.verticalCenter: parent.verticalCenter
                                text: page.t("training.log.training")
                                textFormat: Text.PlainText
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                            }
                            RowLayout {
                                anchors.right: parent.right
                                anchors.rightMargin: 14
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 12
                                TextLink {
                                    objectName: "trainingTasksLink"
                                    text: page.t("training.tasks_link")
                                    onActivated: tasksPopup.open()
                                }
                                TextLink {
                                    objectName: "trainingResumeLink"
                                    text: page.t("training.resume")
                                    enabled: page.selectedTraining && Shell.training.canResume
                                    onActivated: Shell.training.resumeSelected()
                                }
                                TextLink {
                                    objectName: "trainingLossLink"
                                    text: page.t("training.log.loss_link")
                                    onActivated: trainingLossPopup.open()
                                }
                                Text {
                                    visible: trainingLogCard.width > 480 && page.selectedTraining
                                    text: I18n.text("training.log.recent", { count: trainingLogText.lines.length })
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: 11
                                    font.family: "Consolas"
                                }
                            }
                            Rectangle {
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.bottom: parent.bottom
                                height: 1
                                color: Shell.theme.border
                            }
                        }
                        // 卡体 = 真实后端 mono 日志（10px / 行高 1.9 / surface-2 底 / 横向滚动不换行）
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            color: Shell.theme.surfaceAlt
                            ScrollView {
                                id: trainingLogScroll
                                objectName: "trainingTaskScroll"
                                anchors.fill: parent
                                anchors.margins: 12
                                clip: true
                                contentWidth: trainingLogText.implicitWidth + 4
                                contentHeight: trainingLogText.implicitHeight + 4
                                property bool followLatest: true
                                readonly property string logTask: page.trainingTaskId
                                function followTail() {
                                    if (followLatest && contentItem)
                                        contentItem.contentY = Math.max(0, contentHeight - availableHeight)
                                }
                                onLogTaskChanged: { followLatest = true; Qt.callLater(followTail) }
                                onAvailableHeightChanged: Qt.callLater(followTail)
                                onContentHeightChanged: Qt.callLater(followTail)
                                Connections {
                                    target: trainingLogScroll.contentItem
                                    function onMovementEnded() {
                                        trainingLogScroll.followLatest = trainingLogScroll.contentItem.atYEnd
                                    }
                                }
                                ScrollBar.horizontal: ScrollBar { policy: ScrollBar.AsNeeded }
                                ScrollBar.vertical: VScrollBar {
                                    onPressedChanged: if (!pressed)
                                        trainingLogScroll.followLatest = trainingLogScroll.contentItem.atYEnd
                                }
                                Text {
                                    id: trainingLogText
                                    onTextChanged: Qt.callLater(trainingLogScroll.followTail)
                                    readonly property var lines: page.selectedTraining && Shell.training.detailLogTail.length
                                        ? Shell.training.detailLogTail : page.lossChart(page.trainingKind).log_tail || []
                                    text: lines.length ? lines.join("\n")
                                          : page.t("training.log.empty")
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: 11
                                    font.family: "Consolas"
                                    lineHeight: 1.9
                                    wrapMode: Text.NoWrap
                                }
                            }
                        }
                        // 保留 taskProgress 的 parent 锚点（0 高、不可见）
                        Item {
                            id: sovitsLossSlot
                            objectName: "sovitsLossSlot"
                            visible: false
                            implicitHeight: 0
                        }
                        Item {
                            id: gptLossSlot
                            objectName: "gptLossSlot"
                            visible: false
                            implicitHeight: 0
                        }
                    }
                }

                // 参数与本轮推理权重共用滚动区，提交和取消始终可见。
                ColumnLayout {
                    readonly property int railWidth: Math.max(286, Math.min(420, page.width * 0.38))
                    Layout.minimumWidth: railWidth
                    Layout.preferredWidth: railWidth
                    Layout.maximumWidth: railWidth
                    Layout.fillHeight: true
                    spacing: 10
                    ScrollView {
                        id: trainingRailScroll
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        contentWidth: availableWidth
                        contentHeight: trainingRailContent.implicitHeight
                        clip: true
                        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                        ScrollBar.vertical: VScrollBar {}
                        ColumnLayout {
                            id: trainingRailContent
                            width: trainingRailScroll.availableWidth - 10
                            spacing: 10
                            FxCard {
                                Layout.fillWidth: true
                                title: page.t("training.params.title")
                                meta: (page.trainer === "gpt" ? "GPT" : "SoVITS") + " · " + Shell.training.versionLabel
                                FxComboBox {
                                    id: trainingSelector
                                    Layout.fillWidth: true
                                    visible: !page.canvasStep
                                    model: ["SoVITS", "GPT"]
                                    currentIndex: 0
                                    label: model[currentIndex] || ""
                                    onActivated: function(index) {
                                        currentIndex = index
                                        Shell.training.showStageTask(page.trainer)
                                    }
                                }
                                ProfileFields {
                                    inRail: true
                                    enabled: !Shell.training.busy && !Shell.training.confirmRequired
                                    keys: page.trainer === "gpt"
                                        ? ["batch_gpt", "gpt_epochs", "gpt_save_every", "gpt_precision", "gpt_save_latest", "gpt_save_weights", "gpt_dpo"]
                                        : ["batch_sovits", "sovits_epochs", "sovits_save_every", page.lora ? "lora_rank" : "text_low_lr_rate", "is_half", "sovits_save_latest", "sovits_save_weights"]
                                }
                                Caption {
                                    text: page.t("training.params.base_model") + " · " + (page.baseName(page.basePath) || "—")
                                    wrapMode: Text.WrapAnywhere
                                    HoverHandler { id: baseHover }
                                    ToolTip.visible: baseHover.hovered && page.basePath !== ""
                                    ToolTip.text: page.basePath
                                }
                                Caption {
                                    text: Shell.training.profileRows.length ? Shell.training.weightPolicySummary(page.trainingKind) : ""
                                    visible: text !== ""
                                }
                                Caption { visible: text !== ""; text: Shell.training.profileBatchHint }
                                Caption { visible: text !== ""; text: Shell.training.gateText }
                            }
                            // 稿：已产出权重卡（卡头左标题 + 右侧两枚 11px 橙色文本链）
                            Rectangle {
                                id: weightsCard
                                Layout.fillWidth: true
                                implicitHeight: weightsColumn.implicitHeight
                                radius: Shell.theme.radiusLg
                                color: Shell.theme.surface
                                border.width: 1
                                border.color: Shell.theme.border
                                clip: true
                                CardShadow { anchors.fill: parent; cornerRadius: weightsCard.radius }
                                ColumnLayout {
                                    id: weightsColumn
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    spacing: 0
                                    Item {
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: 40
                                        Text {
                                            x: 14
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: page.t("training.weights.produced")
                                            textFormat: Text.PlainText
                                            color: Shell.theme.text
                                            font.pixelSize: Shell.theme.fontCaption
                                            font.weight: Font.DemiBold
                                        }
                                        RowLayout {
                                            anchors.right: parent.right
                                            anchors.rightMargin: 14
                                            anchors.verticalCenter: parent.verticalCenter
                                            spacing: 12
                                            // 断言锚点（auditionlayout）：训练页保留进入模型试听的入口
                                            TextLink {
                                                objectName: "modelPreviewFromTraining"
                                                text: page.t("flow.stage.infer")
                                                onActivated: Shell.fx.requestPage(4)
                                            }
                                            // 断言锚点（trainingproductionentry）：进入音频制作
                                            TextLink {
                                                objectName: "trainingEnterProduction"
                                                text: page.t("workbench.enter_production")
                                                enabled: Shell.training.productionReady && !Shell.training.busy
                                                         && !Shell.productionEntryPending
                                                onActivated: Shell.showProduction()
                                            }
                                        }
                                        Rectangle {
                                            anchors.left: parent.left
                                            anchors.right: parent.right
                                            anchors.bottom: parent.bottom
                                            height: 1
                                            color: Shell.theme.border
                                        }
                                    }
                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        Layout.leftMargin: 14
                                        Layout.rightMargin: 14
                                        Layout.topMargin: 6
                                        Layout.bottomMargin: 10
                                        spacing: 0
                                        Repeater {
                                            model: page.weightRows.slice(0, 4)
                                            delegate: Item {
                                                required property var modelData
                                                Layout.fillWidth: true
                                                implicitHeight: 28
                                                RowLayout {
                                                    anchors.fill: parent
                                                    spacing: 8
                                                    Text {
                                                        text: "E" + modelData.epoch
                                                        textFormat: Text.PlainText
                                                        color: Shell.theme.textDisabled
                                                        font.pixelSize: 11
                                                        font.family: "Consolas"
                                                        Layout.preferredWidth: 52
                                                    }
                                                    Text {
                                                        Layout.fillWidth: true
                                                        text: page.baseName(modelData.path)
                                                        HoverHandler { id: weightHover }
                                                        ToolTip.visible: weightHover.hovered
                                                        ToolTip.text: modelData.path
                                                        textFormat: Text.PlainText
                                                        color: Shell.theme.text
                                                        font.pixelSize: 11
                                                        font.family: "Consolas"
                                                        elide: Text.ElideMiddle
                                                    }
                                                    StatePill {
                                                        text: page.t("training.weights.available")
                                                        state: "done"
                                                    }
                                                }
                                                Rectangle {
                                                    anchors.left: parent.left
                                                    anchors.right: parent.right
                                                    anchors.bottom: parent.bottom
                                                    height: 1
                                                    color: Shell.theme.border
                                                }
                                            }
                                        }
                                        Caption {
                                            visible: page.weightRows.length === 0
                                            text: page.t("flow.dataset.no_artifacts")
                                        }
                                        TextLink {
                                            objectName: "trainingWeightsViewAll"
                                            Layout.topMargin: 6
                                            text: page.t("training.weights.view") + "  ›"
                                            visible: page.weightRows.length > 4 && !page.currentWeights.can_filter
                                            onActivated: weightsPopup.open()
                                        }
                                    }
                                }
                            }
                        }
                    }
                    Caption {
                        text: page.currentWeights.error || ""
                        visible: text !== ""
                        color: Shell.theme.failure
                    }
                    TextLink {
                        objectName: "trainingWeightsViewLink"
                        visible: !!page.currentWeights.can_filter && !Shell.training.confirmRequired
                        text: qsTr("手动选择保存") + "  ›"
                        onActivated: weightsPopup.open()
                    }
                    Caption {
                        visible: Shell.training.confirmRequired
                        text: Shell.training.confirmText
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        visible: Shell.training.confirmRequired
                        FxButton { label: page.t("training.confirm.back"); onActivated: Shell.training.dismissConfirm() }
                        PrimaryButton { label: page.t("training.confirm.accept"); onActivated: Shell.training.acceptConfirm() }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        visible: !Shell.training.confirmRequired
                        FxButton {
                            objectName: "trainingSaveParameters"
                            tier: "footer"
                            label: page.t("training.profile.save")
                            enabled: Shell.training.canSaveProfile && !Shell.training.busy
                            onActivated: Shell.training.saveProfile()
                        }
                        PrimaryButton {
                            objectName: "trainingStart"
                            tier: "footer"
                            Layout.fillWidth: true
                            label: page.trainingActive ? page.t("training.cancel") : qsTr("开始训练")
                            enabled: page.trainingActive
                                     ? page.selectedTraining && Shell.training.canCancel
                                     : Shell.training.canSubmitTraining && !Shell.training.busy
                            onActivated: {
                                if (page.trainingActive) Shell.training.cancelSelected()
                                else Shell.saveTrainingWorkflow(page.trainingKind)
                            }
                        }
                    }
                }
            }
        }
    }
}
