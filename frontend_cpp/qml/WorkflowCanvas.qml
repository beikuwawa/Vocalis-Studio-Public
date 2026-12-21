import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import QtQuick.Effects
import Vocalis 1.0

Item {
    id: canvas
    required property var modelEditor
    signal auditRequested()
    readonly property var overview: Shell.client.canvasOverview || ({})
    readonly property var lanes: overview.available ? overview.lanes : []
    readonly property int selectedLane: lanes.findIndex(row => row.id === Shell.training.currentSpeakerId)
    readonly property var lane: selectedLane >= 0 ? lanes[selectedLane] : ({})
    readonly property bool ready: selectedLane >= 0 && Shell.canvasSpeakerReady
    readonly property bool free: ready && !Shell.trainingWorkflowSaving && !Shell.training.busy
    readonly property var common: overview.shared || ({})
    readonly property var counts: common.production || ({})
    readonly property var audit: common.audit || ({})
    readonly property var build: common.build || ({})
    readonly property string problem: Shell.workspaceError || Shell.training.errorLabel || ""
    readonly property string owner: Shell.client.openedPath + "/" + Shell.training.currentSpeakerId
    property string submittingStage: ""
    onOwnerChanged: {
        submittingStage = ""
        compactAsr.expanded = false
        compactAsr.optionsRequested = false
    }
    readonly property bool confirmTraining: Shell.training.confirmRequired
    onConfirmTrainingChanged: {
        if (confirmTraining && visible && submittingStage && !detail.visible)
            openDetail(submittingStage, submittingStage === "gpt" ? gpt : sovits)
        submittingStage = ""
    }
    property string openedKey: ""
    property Item originCard
    // 训练历史可独立选中。泳道和单套只读同一任务回执，不能拿历史行覆盖它。
    readonly property string trainingOwner: owner + "/" + (lane.version || "")
    property var liveTraining: ({})
    onTrainingOwnerChanged: liveTraining = ({})
    function newerTraining(next, previous) {
        if (!previous.task_id) return true
        if (previous.task_id === next.task_id) {
            if (previous.state !== "running" && next.state === "running") return false
            return next.updated >= previous.updated
        }
        if (previous.retry_of === next.task_id) return false
        if (next.retry_of === previous.task_id) return true
        if (next.status === "queued" && previous.state === "running" && previous.status !== "queued") return false
        return next.created > previous.created || (next.created === previous.created && next.updated > previous.updated)
    }
    function station(key) {
        const saved = (lane.stations || ({}))[key] || ({})
        if (key !== "gpt" && key !== "sovits") return saved
        const live = liveTraining[key]
        return live && newerTraining(live, saved) ? live : saved
    }
    Connections {
        target: Shell.client
        function onTrainingEvent(op, payload) {
            const change = payload.canvas_task
            if (op !== "task.changed" || !change || (change.key !== "gpt" && change.key !== "sovits")
                || payload.project_id !== Shell.client.openedProjectId || payload.speaker_id !== canvas.lane.id
                || (canvas.lane.version && change.version !== canvas.lane.version)
                || !canvas.newerTraining(change.fields, canvas.station(change.key))) return
            const current = Object.assign({}, canvas.liveTraining)
            current[change.key] = Object.assign({epochs: payload.training_progress}, change.fields)
            canvas.liveTraining = current
        }
    }
    function status(s) {
        if (s.historical && s.state === "active") return qsTr("有历史产物")
        return ({idle:qsTr("未开始"), active:qsTr("部分完成"), running:qsTr("进行中"),
                 done:qsTr("已完成"), failed:qsTr("失败"), cancelled:qsTr("已取消"),
                 blocked:qsTr("需处理"), stale:qsTr("结果过期")})[s.state] || qsTr("待核实")
    }
    function tone(state) {
        return state === "done" ? Shell.theme.success
             : ["failed","blocked"].includes(state) ? Shell.theme.failure
             : ["running","active"].includes(state) ? Shell.theme.accentText : Shell.theme.textSecondary
    }
    function progressText(s) {
        return s && s.count >= 0 && s.count !== null && s.total > 0 ? s.count + " / " + s.total : "—"
    }
    function openDetail(key, card) {
        if (detail.visible) return
        originCard = card
        openedKey = key
        Shell.training.showStageTask(key)
        if (key === "audition") Shell.setCanvasAuditionActive(true)
        detail.open()
    }
    function refresh() {
        if (visible && Shell.client.openedPath) Shell.client.refreshCanvasOverview()
    }
    onVisibleChanged: {
        if (!visible && detail.visible) detail.close()
        if (visible && Shell.pack.hasProject) Qt.callLater(refresh)
    }
    Connections {
        target: Shell.infer
        function onExternalModelCommitted() { canvas.refresh() }
    }
    Connections {
        target: Shell.annotate
        function onListImported() { canvas.refresh() }
    }
    readonly property bool taskActive: Shell.training.selectedTaskActive || Shell.annotate.busy || Shell.dataset.taskActive
    onTaskActiveChanged: if (ready) Qt.callLater(refresh)
    FolderDialog {
        id: datasetDirectory
        property string owner
        onAccepted: if (canvas.ready && owner === canvas.owner)
                        Shell.training.setDraftField(0, Shell.localPath(selectedFolder))
    }
    AnnotationListActions {
        id: labels
        objectName: "canvasListActions"
        reviewEnabled: false
        active: canvas.visible && !detail.visible && canvas.ready && Shell.annotate.hasSession
    }

    component Caption: Text {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        font.pixelSize: 14
        color: Shell.theme.textSecondary
        elide: Text.ElideRight
        textFormat: Text.PlainText
        ToolTip.visible: truncated && labelHover.hovered
        ToolTip.text: text
        HoverHandler { id: labelHover }
    }
    component Action: FxButton {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.preferredHeight: 36
        tier: "header"
        elideLabel: true
    }
    component MainAction: PrimaryButton {
        Layout.fillWidth: true
        Layout.preferredHeight: 38
    }
    component Node: Rectangle {
        id: node
        required property string step
        required property string number
        required property string title
        default property alias childrenContent: inner.data
        objectName: "stage_" + step
        radius: 15
        color: Shell.theme.surface
        border.color: Shell.theme.borderStrong
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 16
            spacing: 12
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Text {
                    text: node.number; color: Shell.theme.accentText
                    font.pixelSize: 14; font.weight: Font.DemiBold; font.family: "Consolas"
                }
                Caption {
                    text: node.title
                    font.pixelSize: 19
                    font.weight: Font.DemiBold
                    color: Shell.theme.text
                }
                FxButton {
                    objectName: "canvasExpand_" + node.step
                    Accessible.name: qsTr("展开") + node.title
                    tier: "icon"; label: ""
                    Layout.preferredWidth: 30; Layout.preferredHeight: 30
                    enabled: ["production","pack"].includes(node.step) || canvas.ready
                    onActivated: canvas.openDetail(node.step, node)
                    Item {
                        anchors.centerIn: parent
                        width: 14; height: 14
                        Repeater {
                            model: 2
                            delegate: Item {
                                required property int index
                                anchors.fill: parent
                                rotation: index * 180
                                Rectangle { width: 6; height: 2; color: Shell.theme.textSecondary }
                                Rectangle { width: 2; height: 6; color: Shell.theme.textSecondary }
                            }
                        }
                    }
                }
            }
            Rectangle { Layout.fillWidth: true; height: 1; color: Shell.theme.border }
            ColumnLayout { id: inner; Layout.fillWidth: true; Layout.fillHeight: true; spacing: 9 }
        }
    }

    component Trainer: Node {
        id: trainer
        property var record: canvas.station(step)
        readonly property int availableWeights: pair.inventory[step]
            ? pair.inventory[step].filter(row => row.origin !== "local_gsv").length : record.count || 0
        property bool selected: canvas.ready && record.task_id === Shell.training.selectedTaskId
        property bool running: record.state === "running"
        property real progress: record.epochs?.fraction ?? (selected && running
                ? (Shell.training.progressSnapshot.total_epochs > 0 ? Shell.training.selectedTaskProgress : -1)
                : typeof record.progress === "number" ? record.progress : -1)
        width: 188; height: 216
        Caption {
            text: trainer.running ? qsTr("训练中") : canvas.status(trainer.record)
            color: canvas.tone(trainer.running ? "running" : trainer.record.state)
            font.pixelSize: 17; font.weight: Font.DemiBold
        }
        FxProgressBar {
            Layout.fillWidth: true; Layout.minimumWidth: 0
            visible: trainer.running
            active: trainer.running; indeterminate: trainer.progress < 0
            value: Math.max(0, trainer.progress)
        }
        Caption {
            maximumLineCount: 3
            wrapMode: Text.Wrap
            clip: true
            text: trainer.running && trainer.selected ? Shell.training.selectedTaskProgressLabel
              : trainer.record.error || (trainer.availableWeights > 0 ? qsTr("可选权重 %1 份").arg(trainer.availableWeights)
              : canvas.station("format").state !== "done" ? qsTr("请先完成格式化") : qsTr("尚无训练产物"))
        }
        Item { Layout.fillHeight: true }
        MainAction {
            objectName: "canvasTrain_" + trainer.step
            label: qsTr("开始训练")
            enabled: canvas.free && !trainer.running && Shell.training.canSubmitTraining
            onActivated: {
                canvas.submittingStage = trainer.step
                Shell.saveTrainingWorkflow(trainer.step + "_train")
            }
        }
    }

    readonly property bool software: GraphicsInfo.api === GraphicsInfo.Software
    Rectangle {
        color: Shell.theme.bg
        anchors.fill: parent
        enabled: !detail.visible
        layer.enabled: detail.visible && canvas.software
        layer.smooth: true
        layer.textureSize: Qt.size(Math.max(1,width/5), Math.max(1,height/5))
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 20; anchors.rightMargin: 20
            anchors.topMargin: 8; anchors.bottomMargin: 16
            spacing: 16
            layer.enabled: detail.visible && !canvas.software
            layer.effect: MultiEffect { blurEnabled: true; blurMax: 12; blur: 0.48 }
            Rectangle {
                Layout.fillHeight: true; Layout.fillWidth: true
                Layout.minimumWidth: 0
                radius: 16; color: Shell.theme.surfaceAlt; border.color: Shell.theme.border
                RowLayout {
                    id: toolbar
                    anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
                    spacing: 8
                    FxComboBox {
                        objectName: "canvasSpeaker"
                        Layout.preferredWidth: Math.min(202, toolbar.width * 0.31)
                        Layout.minimumWidth: 0
                        enabled: canvas.lanes.length > 1 && !Shell.trainingWorkflowSaving
                        model: canvas.lanes.map(row => row.name)
                        currentIndex: canvas.selectedLane
                        label: canvas.lane.name || (canvas.problem ? qsTr("说话人未就绪") : qsTr("正在读取说话人…"))
                        onActivated: function(index) { Shell.selectCanvasSpeaker(canvas.lanes[index].id) }
                    }
                    Caption {
                        maximumLineCount: 2
                        wrapMode: Text.Wrap
                        clip: true
                        readonly property string datasetLanguage: canvas.ready && Shell.annotate.snapshotSpeaker === canvas.lane.id
                            && Shell.annotate.languageLabel !== "—" ? Shell.annotate.languageLabel : ""
                        text: canvas.problem || ((canvas.lane.version || "") + (datasetLanguage
                              ? qsTr(" · 数据集 ") + I18n.text("flow.asr.lang." + datasetLanguage) : ""))
                        color: canvas.problem ? Shell.theme.failure : Shell.theme.textSecondary
                    }
                    FxButton {
                        objectName: "retryCanvasSpeaker"
                        visible: !canvas.ready && !!Shell.training.errorLabel
                        tier: "header"; label: qsTr("重试读取")
                        onActivated: Shell.training.retrySpeakerRead()
                    }
                    FxButton { tier: "icon"; label: "−"; onActivated: view.adjust(1/1.2) }
                    Text {
                        text: Math.round(graph.scale * 100) + "%"
                        font.pixelSize: 13; color: Shell.theme.textSecondary
                    }
                    FxButton { tier: "icon"; label: "+"; onActivated: view.adjust(1.2) }
                    FxButton { tier: "header"; label: qsTr("适应窗口"); onActivated: view.fit() }
                }

                Flickable {
                    id: view
                    objectName: "canvasViewport"
                    anchors { top: toolbar.bottom; left: parent.left; right: parent.right; bottom: parent.bottom; margins: 6 }
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds
                    contentWidth: Math.max(width, graph.width * graph.scale + 24)
                    contentHeight: Math.max(height, graph.height * graph.scale + 24)
                    property real factor: 1
                    function fit() { factor = 1; contentX = 0; contentY = 0 }
                    function adjust(multiplier, x = width/2, y = height/2) {
                        const point = mapToItem(graph,x,y)
                        factor = Math.max(0.65, Math.min(3.5, factor * multiplier))
                        contentX = Math.max(0, Math.min(contentWidth-width, graph.x + point.x*graph.scale - x))
                        contentY = Math.max(0, Math.min(contentHeight-height, graph.y + point.y*graph.scale - y))
                    }
                    WheelHandler {
                        target: null; acceptedModifiers: Qt.ControlModifier
                        onWheel: event => view.adjust(event.angleDelta.y > 0 ? 1.12 : 1/1.12, point.position.x, point.position.y)
                    }
                    Item {
                        id: graph
                        width: 1376
                        height: Math.min(850, Math.max(654, (view.height-24)*width / Math.max(1,view.width-24)))
                        x: (view.contentWidth-width*scale)/2; y: (view.contentHeight-height*scale)/2
                        transformOrigin: Item.TopLeft
                        scale: Math.max(0.05,Math.min((view.width-24)/width,(view.height-24)/height))*view.factor
                        Canvas {
                            id: wires
                            anchors.fill: parent
                            property color stroke: Shell.theme.accent
                            onStrokeChanged: requestPaint()
                            onHeightChanged: requestPaint()
                            onPaint: {
                                const c = getContext("2d")
                                c.reset()
                                c.lineWidth = 2.3
                                c.strokeStyle = stroke
                                function port(x,y) {
                                    c.beginPath()
                                    c.arc(x,y,5,0,Math.PI*2)
                                    c.fillStyle = stroke
                                    c.fill()
                                }
                                function connect(a,b,from=0.5,to=0.5) {
                                    const x = a.x + a.width, y = a.y+a.height*from
                                    const u = b.x, v = b.y+b.height*to
                                    const mid = (x + u)/2
                                    c.beginPath(); c.moveTo(x,y)
                                    c.bezierCurveTo(mid,y,mid,v,u,v); c.stroke()
                                    port(x,y); port(u,v)
                                }
                                function down(a,b) {
                                    const x = a.x+a.width/2, y = a.y+a.height
                                    c.beginPath(); c.moveTo(x,y); c.lineTo(x,b.y)
                                    c.moveTo(x-6,b.y-18); c.lineTo(x,b.y-11); c.lineTo(x+6,b.y-18)
                                    c.stroke(); port(x,y); port(x,b.y)
                                }
                                down(dataset,annotation)
                                connect(dataset,format,0.66,0.32)
                                connect(annotation,format,0.4,0.68)
                                connect(format,sovits,0.5,0.6)
                                connect(format,gpt,0.5,0.4)
                                connect(sovits,pairNode,0.6,0.5)
                                connect(gpt,pairNode,0.4,0.5)
                                connect(pairNode,production,0.5,0.64)
                                down(production,pack)
                            }
                        }
                        Text {
                            x: dataset.width/2+12
                            y: (dataset.height+annotation.y-height)/2
                            text: "ASR"; color: Shell.theme.accentText; font.pixelSize: 15; font.weight: Font.DemiBold
                        }
                        Node {
                            id: dataset
                            step: "dataset"; number: "01"; title: qsTr("数据集")
                            width: 290; height: 330
                            RowLayout {
                                Layout.fillWidth: true
                                Caption {
                                    text: canvas.ready && Shell.training.draftAudioDir ? Shell.training.draftAudioDir : qsTr("未选择音频目录")
                                    elide: Text.ElideMiddle
                                }
                                FxButton {
                                    tier: "header"; label: qsTr("更换")
                                    enabled: canvas.free && !Shell.annotate.busy
                                    onActivated: { datasetDirectory.owner = canvas.owner; datasetDirectory.open() }
                                }
                            }
                            AsrRecognitionControls {
                                id: compactAsr
                                Layout.fillWidth: true; Layout.minimumWidth: 0
                                enabled: canvas.ready
                                compactCanvas: true; deferProbe: true
                                spacing: 5
                                settings: Shell.annotate.asrSettings
                                settingsReady: canvas.ready && Shell.annotate.snapshotSpeaker === Shell.training.currentSpeakerId
                                               && Shell.annotate.asrSettingsLoaded
                                actionBelow: true
                                actionLabel: qsTr("启动 ASR 打标")
                                actionName: "compactAsr"
                                canStart: canvas.free && Shell.annotate.hasSession && !!Shell.training.draftAudioDir
                                running: Shell.annotate.busy
                                canCancel: Shell.annotate.canCancelRead
                                progress: Shell.annotate.progress
                                statusText: Shell.annotate.statusLabel
                                errorText: Shell.annotate.asrSettingsError || Shell.annotate.errorLabel
                                onEdited: function(next) { Shell.annotate.setAsrSettings(next) }
                                onStartRequested: function(next) { Shell.saveTrainingWorkflow("asr", next) }
                                onCancelRequested: Shell.annotate.cancelAsr()
                            }
                            Item { Layout.fillHeight: true }
                        }
                        Node {
                            id: annotation
                            step: "asr"; number: "02"; title: qsTr("打标文件")
                            width: dataset.width; height: 232; y: graph.height-height
                            Caption {
                                text: labels.hasRevision ? qsTr("标注 %1 条").arg(canvas.station("asr").total ?? Shell.annotate.rows.count)
                                      + (Shell.training.annotationReady ? qsTr(" · 已就绪") : qsTr(" · 请核对"))
                                    : canvas.station("asr").state === "running" ? qsTr("识别中") : qsTr("等待识别或导入标注")
                                color: labels.hasRevision && Shell.training.annotationReady ? Shell.theme.success : Shell.theme.textSecondary
                            }
                            Action {
                                objectName: "canvasImportList"
                                label: qsTr("导入 .list")
                                enabled: labels.active && canvas.free && !Shell.annotate.importBusy
                                onActivated: labels.chooseList()
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                Action {
                                    objectName: "canvasReview"; label: qsTr("校对标注")
                                    enabled: labels.active && labels.hasRevision
                                    onActivated: canvas.openDetail("asr", annotation)
                                }
                                Action {
                                    label: qsTr("导出标注")
                                    enabled: labels.active && labels.hasRevision
                                    onActivated: labels.exportList()
                                }
                            }
                        }
                        Node {
                            id: format
                            step: "format"; number: "03"; title: qsTr("数据集格式化")
                            x: 334; y: (graph.height-height)/2; width: 220; height: 254
                            readonly property var dataState: canvas.station("format")
                            readonly property bool activeTask: canvas.ready && Shell.training.selectedTaskActive
                                                               && Shell.training.selectedTaskRawKind.startsWith("dataset_")
                            // 任务由训练控制器提交，数据集面板需要先接上新任务的日志和后续回执。
                            onActiveTaskChanged: if (activeTask && !Shell.dataset.taskActive) Shell.dataset.reload()
                            readonly property var stages: activeTask ? (Shell.training.progressSnapshot.stages || []) : []
                            Caption {
                                text: !labels.hasRevision && format.dataState.state !== "done" ? qsTr("需先导入或生成标注")
                                      : format.dataState.error || canvas.status(format.dataState)
                                color: canvas.tone(format.dataState.state)
                                wrapMode: Text.Wrap; maximumLineCount: 2
                            }
                            MainAction {
                                objectName: "canvasFormat"; label: qsTr("一键三连")
                                enabled: canvas.free && !format.activeTask && format.dataState.state !== "running"
                                         && Shell.dataset.canFormat && labels.hasRevision && !Shell.annotate.busy
                                onActivated: Shell.saveTrainingWorkflow("dataset_all")
                            }
                            Row {
                                id: steps
                                Layout.fillWidth: true; spacing: 0
                                Repeater {
                                    model: ["1a","1b","1c"]
                                    delegate: Column {
                                        required property string modelData
                                        width: steps.width / 3
                                        spacing: 6
                                        readonly property var live: format.stages.find(step => step.key === modelData)
                                        readonly property string result: live ? live.state : (format.dataState.stages || ({}))[modelData] || "idle"
                                        Text {
                                            anchors.horizontalCenter: parent.horizontalCenter
                                            text: modelData.toUpperCase()
                                            font.pixelSize: 15; font.weight: Font.DemiBold; color: Shell.theme.text
                                        }
                                        Text {
                                            anchors.horizontalCenter: parent.horizontalCenter
                                            text: liveLabel(parent.result)
                                            function liveLabel(value) {
                                                if (value === "pending" || value === "queued") return qsTr("等待中")
                                                return canvas.status({state:value})
                                            }
                                            color: canvas.tone(parent.result); font.pixelSize: 13
                                        }
                                    }
                                }
                            }
                        }
                        Trainer { id: sovits; step: "sovits"; number: "04"; title: "SoVITS"; x: 598; y: 56 }
                        Trainer { id: gpt; step: "gpt"; number: "05"; title: "GPT"; x: sovits.x; y: graph.height-height-sovits.y }
                        Node {
                            id: pairNode
                            step: "audition"; number: "06"; title: qsTr("组合 / 试听")
                            x: 830; y: (graph.height-height)/2; width: 304; height: 378
                            WorkflowModelPair {
                                id: pair
                                Layout.fillWidth: true; Layout.minimumWidth: 0
                                ready: canvas.ready
                                editor: canvas.modelEditor
                            }
                            MainAction {
                                label: qsTr("参考音频与试听")
                                enabled: canvas.ready
                                onActivated: canvas.openDetail("audition", pairNode)
                            }
                        }
                        Node {
                            id: production
                            step: "production"; number: "07"; title: qsTr("音频制作")
                            x: 1178; y: sovits.y; width: 198; height: 242
                            Repeater {
                                model: [{label: qsTr("未制作"), key:"not_generated"},
                                        {label: qsTr("未导出"), key:"not_exported"},
                                        {label: qsTr("已导出"), key:"exported"}]
                                delegate: RowLayout {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    Caption { text: parent.modelData.label }
                                    Text {
                                        text: canvas.counts[parent.modelData.key] ?? "—"
                                        font.pixelSize: 17; font.weight: Font.DemiBold; color: Shell.theme.text
                                    }
                                }
                            }
                            MainAction {
                                objectName: "canvasProduction"; label: qsTr("进入制作")
                                onActivated: Shell.showProduction()
                            }
                        }
                        Node {
                            id: pack
                            step: "pack"; number: "08"; title: qsTr("校对 / 打包")
                            x: production.x; y: graph.height-height-production.y; width: production.width; height: 216
                            Caption {
                                text: qsTr("审计  ") + (canvas.audit.stale ? qsTr("结果过期") : canvas.audit.state === "unknown" ? qsTr("未审计") : canvas.status(canvas.audit))
                                color: canvas.tone(canvas.audit.state)
                            }
                            Caption {
                                text: "Bank  " + (canvas.build.state === "unknown" ? qsTr("本次未构建") : canvas.status(canvas.build))
                                color: canvas.tone(canvas.build.state)
                            }
                            MainAction {
                                objectName: "canvasAudit"; label: qsTr("查看产物审计")
                                onActivated: canvas.auditRequested()
                            }
                        }
                    }
                }
            }

            ScrollView {
                Layout.fillHeight: true
                Layout.preferredWidth: Math.min(334,Math.max(244,canvas.width * 0.214))
                contentWidth: availableWidth
                clip: true
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ColumnLayout {
                    width: parent.width
                    spacing: 12
                    SideCard {
                        objectName: "workspaceCompletionCard"
                        name: qsTr("整体齐套")
                        RowLayout {
                            Layout.fillWidth: true
                            Caption {
                                text: canvas.progressText(canvas.counts)
                                font.pixelSize: 27; font.weight: Font.DemiBold; color: Shell.theme.text
                            }
                            Text {
                                text: canvas.counts.total > 0 ? Math.floor(canvas.counts.count*100/canvas.counts.total) + "%" : "—"
                                font.pixelSize: 17; color: Shell.theme.accentText
                            }
                        }
                        Bar { dataRow: canvas.counts }
                        Caption {
                            text: qsTr("已生成 %1    待生成 %2").arg(canvas.counts.count ?? "—").arg(canvas.counts.not_generated ?? "—")
                        }
                    }
                    SideCard {
                        name: qsTr("说话人")
                        Repeater {
                            model: canvas.lanes
                            delegate: ColumnLayout {
                                id: person
                                required property var modelData
                                readonly property var stats: modelData.production || ({})
                                Layout.fillWidth: true
                                RowLayout {
                                    Layout.fillWidth: true
                                    FxButton {
                                        objectName: "canvasSpeaker_" + person.modelData.id
                                        label: person.modelData.name; tier: "header"; elideLabel: true
                                        Layout.fillWidth: true; Layout.minimumWidth: 0
                                        enabled: !Shell.trainingWorkflowSaving
                                        onActivated: if (canvas.lane.id !== person.modelData.id)
                                                         Shell.selectCanvasSpeaker(person.modelData.id)
                                    }
                                    Text {
                                        font.pixelSize: 13
                                        color: canvas.lane.id === person.modelData.id ? Shell.theme.accentText : Shell.theme.textSecondary
                                        text: person.stats.total > 0 ? canvas.progressText(person.stats)
                                                : person.stats.count != null ? qsTr("已制作 %1").arg(person.stats.count) : "—"
                                    }
                                }
                                Bar { dataRow: person.stats; visible: dataRow.total > 0 }
                            }
                        }
                    }
                    SideCard {
                        name: qsTr("快捷")
                        GridLayout {
                            columns: 2
                            uniformCellWidths: true
                            rowSpacing: 8; columnSpacing: 8
                            Layout.fillWidth: true
                            Action {
                                id: custom
                                objectName: "quickCustom"
                                label: qsTr("自定义配置")
                                enabled: canvas.ready
                                onActivated: canvas.openDetail("custom", custom)
                            }
                            Action {
                                objectName: "quickProduction"
                                label: qsTr("音频制作"); onActivated: Shell.showProduction()
                            }
                            Action {
                                objectName: "quickAudit"
                                label: qsTr("校验 · 产物审计"); onActivated: canvas.auditRequested()
                            }
                            Action {
                                objectName: "quickBank"
                                label: qsTr("构建 · Bank"); onActivated: Shell.setPage(11)
                            }
                        }
                    }
                }
            }
        }
    }
    component Bar: Rectangle {
        required property var dataRow
        Layout.fillWidth: true
        height: 5; radius: 3; color: Shell.theme.border
        Rectangle {
            height: parent.height; radius: 3; color: Shell.theme.accent
            width: parent.dataRow.total > 0 ? parent.width * parent.dataRow.count / parent.dataRow.total : 0
        }
    }
    component SideCard: Rectangle {
        id: side
        required property string name
        default property alias rows: stack.data
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        implicitHeight: stack.implicitHeight + 32
        color: Shell.theme.surface; border.color: Shell.theme.border; radius: 14
        ColumnLayout {
            id: stack
            anchors { top: parent.top; left: parent.left; right: parent.right; margins: 16 }
            spacing: 12
            Text { text: side.name; color: Shell.theme.text; font.pixelSize: 17; font.weight: Font.DemiBold }
        }
    }
    Popup {
        id: detail
        objectName: "workflowDetail"
        parent: Overlay.overlay
        anchors.centerIn: parent
        modal: true; dim: true; focus: true
        onOpened: if (annotationPage) closeDetail.forceActiveFocus()
        readonly property bool annotationPage: canvas.openedKey === "dataset" || canvas.openedKey === "asr"
        closePolicy: annotationPage ? Popup.NoAutoClose : Popup.CloseOnEscape
        function requestClose() {
            if (annotationPage && expandedPage.item) expandedPage.item.requestClose()
            else close()
        }
        padding: 0
        readonly property bool compact: ["custom","pack","production"].includes(canvas.openedKey)
        width: Math.min(parent.width - 44, compact ? (canvas.openedKey === "custom" ? 850 : 560) : 1420)
        height: Math.min(parent.height - 52, compact ? (canvas.openedKey === "custom" ? 530 : 386) : 960)
        property real reveal: 0
        readonly property rect fromRect: {
            const item = canvas.originCard
            if (!visible || !item || !item.parent || !parent) return Qt.rect(0,0,width,height)
            const p = item.mapToItem(parent,0,0)
            const q = item.mapToItem(parent,item.width,item.height)
            return Qt.rect(p.x,p.y,q.x-p.x,q.y-p.y)
        }
        Overlay.modal: Rectangle { color: "#420f1012" }
        background: Item {}
        enter: Transition {
            NumberAnimation {
                target: detail; property: "reveal"; from: 0; to: 1
                duration: Shell.theme.animationsEnabled ? Shell.theme.durationBase : 0
                easing.type: Easing.BezierSpline; easing.bezierCurve: Shell.theme.curveEnter
            }
        }
        exit: Transition {
            NumberAnimation {
                target: detail; property: "reveal"; to: 0
                duration: Shell.theme.animationsEnabled ? Shell.theme.durationExitFast : 0
                easing.type: Easing.BezierSpline; easing.bezierCurve: Shell.theme.curveExit
            }
        }
        onClosed: {
            if (canvas.openedKey === "audition") {
                Shell.setCanvasAuditionActive(false)
                // 试听控制器重建会话时会清掉候选。关闭后只恢复目录，不选权重。
                pair.requestedOwner = ""
                Qt.callLater(pair.refresh)
                Qt.callLater(canvas.refresh)
            }
            canvas.openedKey = ""
            if (canvas.visible && canvas.originCard) canvas.originCard.forceActiveFocus()
            canvas.originCard = null
        }
        contentItem: Rectangle {
            Keys.onEscapePressed: detail.requestClose()
            color: Shell.theme.bg; radius: 18; border.color: Shell.theme.borderStrong
            transform: [
                Scale {
                    xScale: detail.reveal + (1-detail.reveal)*detail.fromRect.width/detail.width
                    yScale: detail.reveal + (1-detail.reveal)*detail.fromRect.height/detail.height
                },
                Translate {
                    x: (detail.fromRect.x - detail.x)*(1-detail.reveal)
                    y: (detail.fromRect.y - detail.y)*(1-detail.reveal)
                }
            ]
            ColumnLayout {
                anchors.fill: parent; anchors.margins: 16; spacing: 10
                opacity: Math.max(0,detail.reveal*2-1)
                RowLayout {
                    Layout.fillWidth: true
                    Caption {
                        text: canvas.openedKey === "custom" ? qsTr("自定义配置")
                              : canvas.originCard ? canvas.originCard.title || "" : ""
                        font.pixelSize: 20; color: Shell.theme.text; font.weight: Font.DemiBold
                    }
                    Text { text: detail.compact ? "" : canvas.lane.name || ""; color: Shell.theme.textSecondary }
                    FxButton {
                        id: closeDetail
                        objectName: "canvasClose"; tier: "header"; label: qsTr("返回画布")
                        onActivated: detail.requestClose()
                    }
                }
                ScrollView {
                    id: detailScroll
                    Layout.fillWidth: true; Layout.fillHeight: true
                    implicitHeight: 0
                    contentWidth: availableWidth
                    contentHeight: Math.max(availableHeight, detail.annotationPage ? 454 : detail.compact ? 288 : 740)
                    clip: true
                    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                    Loader {
                        id: expandedPage
                        width: detailScroll.availableWidth
                        height: detailScroll.contentHeight
                        active: detail.visible && !!canvas.openedKey
                        sourceComponent: detail.annotationPage ? annotationPanel
                            : canvas.openedKey === "audition" ? auditionPanel
                            : canvas.openedKey === "custom" ? configurationPanel
                            : detail.compact ? linkPanel : trainingPanel
                    }
                }
            }
        }
    }
    Component {
        id: annotationPanel
        CanvasAnnotationPane {
            datasetMode: canvas.openedKey === "dataset"
            onCloseReady: detail.close()
        }
    }
    Component {
        id: trainingPanel
        TrainingWorkflow { canvasStep: canvas.openedKey; enabled: canvas.ready }
    }
    Component {
        id: auditionPanel
        PageInfer { embedded: true; enabled: canvas.ready }
    }
    Component {
        id: configurationPanel
        RowLayout {
            spacing: 22
            ListView {
                id: speakerList
                Layout.fillWidth: true; Layout.fillHeight: true
                Layout.preferredWidth: 420
                Layout.minimumWidth: 0
                spacing: 10; clip: true
                model: canvas.lanes
                currentIndex: canvas.selectedLane
                ScrollBar.vertical: VScrollBar {}
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    readonly property var chosen: modelData.model || ({})
                    readonly property bool current: canvas.lane.id === modelData.id
                    objectName: "configSpeaker_" + modelData.id
                    width: speakerList.width-8; height: 112; radius: 12
                    color: current ? Shell.theme.tint : Shell.theme.surface
                    border.color: current ? Shell.theme.accent : Shell.theme.border
                    ColumnLayout {
                        anchors.fill: parent; anchors.margins: 14
                        Caption {
                            text: row.modelData.name + "    " + (row.modelData.version || qsTr("版本未设置"))
                            font.pixelSize: 17; font.weight: Font.DemiBold; color: Shell.theme.text
                        }
                        Caption { text: "GPT      " + (row.chosen.gpt || qsTr("未配置")); elide: Text.ElideMiddle }
                        Caption { text: "SoVITS  " + (row.chosen.sovits || qsTr("未配置")); elide: Text.ElideMiddle }
                    }
                    TapHandler {
                        enabled: !Shell.trainingWorkflowSaving
                        onTapped: if (!row.current) Shell.selectCanvasSpeaker(row.modelData.id)
                    }
                }
            }
            ColumnLayout {
                Layout.preferredWidth: Math.min(330,parent.width*0.44)
                Layout.maximumWidth: 330
                Layout.minimumWidth: 268
                Layout.fillHeight: true
                spacing: 16
                Caption {
                    text: canvas.lane.name || ""
                    font.weight: Font.DemiBold; font.pixelSize: 18; color: Shell.theme.text
                }
                WorkflowModelPair {
                    id: customPair
                    Layout.fillWidth: true
                    ready: canvas.ready
                    editor: canvas.modelEditor
                    // 目录由画布上的选择器请求一次，两个视图读同一份保存状态。
                    fetchInventory: false
                }
                Caption {
                    text: canvas.problem || qsTr("确认保存后，仅更新当前说话人的组合。")
                    wrapMode: Text.Wrap
                }
                Item { Layout.fillHeight: true }
            }
        }
    }
    Component {
        id: linkPanel
        ColumnLayout {
            spacing: 12
            readonly property bool packing: canvas.openedKey === "pack"
            Caption {
                text: parent.packing ? qsTr("校对与构建") : qsTr("已制作 %1").arg(canvas.progressText(canvas.counts))
                font.pixelSize: 21; font.weight: Font.DemiBold; color: Shell.theme.text
            }
            Caption {
                text: parent.packing
                    ? (canvas.audit.stale ? qsTr("审计结果已过期") : canvas.audit.state === "unknown" ? qsTr("尚未审计成品") :
                        qsTr("产物审计 %1   %2").arg(canvas.status(canvas.audit)).arg(canvas.progressText(canvas.audit)))
                    : qsTr("未制作 %1    已入轨未导出 %2    已导出 %3")
                       .arg(canvas.counts.not_generated ?? "—").arg(canvas.counts.not_exported ?? "—").arg(canvas.counts.exported ?? "—")
            }
            Caption {
                visible: parent.packing
                text: canvas.build.state === "unknown" ? qsTr("本次尚未构建") : "Bank  " + canvas.status(canvas.build)
            }
            Item { Layout.fillHeight: true }
            Action {
                visible: parent.packing && !!canvas.build.directory
                label: canvas.build.historical ? qsTr("查看历史 Bank 目录") : qsTr("查看 Bank 目录")
                onActivated: Shell.openLocalPath(canvas.build.directory)
            }
            RowLayout {
                Layout.fillWidth: true
                visible: canvas.openedKey === "pack"
                Action {
                    objectName: "detailAudit"
                    label: Shell.client.openedCategory === "air" ? qsTr("校对 / 打包与分配") : qsTr("校对 / 打包")
                    onActivated: Shell.setPage(9)
                }
                MainAction { objectName: "detailBank"; label: qsTr("FMOD 设置与构建"); onActivated: Shell.setPage(11) }
            }
            MainAction { visible: !parent.packing; label: qsTr("进入音频制作"); onActivated: Shell.showProduction() }
        }
    }
}
