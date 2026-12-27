import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: desk
    objectName: "patchDesk"
    required property var flowPage
    required property var shownRows
    required property string category
    required property string language
    required property var modelEditor
    property string audioDir: ""
    property string currentId: ""
    signal trackChanged(string id)
    signal adoptSilence(string id, string speakerId)
    readonly property var controller: category === "land" ? Shell.land : Shell.air
    readonly property bool hasDraft: controller.hasUnsavedText || controller.textWritePending
    readonly property bool activeDesk: visible && Shell.page === 7 && Shell.client.patchProject
                                       && Shell.client.openedCategory === category
                                       && Shell.client.openedLanguage === language
    readonly property var speakers: Shell.infer.productionSpeakers
    readonly property string speakerId: Shell.infer.productionSpeakerId
    readonly property bool speakerReady: !!speakerId && !Shell.infer.productionSpeakerPending
        && !Shell.infer.referenceManager.active && !controller.generating && !controller.audioBusy
        && !controller.textWritePending
    readonly property bool canChooseSpeaker: speakerReady && !Shell.infer.externalModelBusy
    readonly property bool compact: width < 850
    readonly property int position: !shownRows.count ? -1
        : Math.min(shownRows.count - 1, flowPage.positionFor(shownRows, flowPage.positions[currentId] ?? 0))
    readonly property var current: position >= 0 && position < shownRows.count ? shownRows.get(position).row : null
    readonly property string slotId: current ? current.item_id || current.id : ""
    readonly property bool bound: !!slotId && currentId === current.id && controller.selectedItemId === slotId
    readonly property string sourcePath: !current ? "" : current.silence_path
        || (current.source ? audioDir + "/" + current.source : "")
    readonly property bool hasSource: !!sourcePath && !current.track_path
    readonly property var labels: ({missing:qsTr("缺失"), invalid:qsTr("已失效"), pending:qsTr("待通过"),
                                    review:qsTr("需确认"), made:qsTr("待通过"), silence:qsTr("静音占位")})
    readonly property bool passing: flowPage.owner.operation === "pass"
    readonly property var comparison: Shell.tools.patchPlayer
    property bool initialized: false
    property bool commitCard: false
    onSpeakerIdChanged: commitCard = false
    Connections {
        target: Shell.infer
        function onSelectionChanged() {
            if (!desk.commitCard) return
            desk.commitCard = false
            if (desk.activeDesk && Shell.infer.hasCard && Shell.infer.canSaveSynthesis) Shell.infer.saveSynthesis()
        }
    }
    implicitHeight: 610

    function reloadTrack() {
        if (activeDesk && bound) controller.refresh()
    }
    function openModels() {
        Shell.tools.patchPlayer.clear()
        controller.pauseAudio()
        setup.open()
    }
    function syncRow() {
        if (!activeDesk || !initialized) return
        if (!current) {
            currentId = ""
            return
        }
        if (currentId !== current.id) {
            currentId = current.id
            return
        }
        if (!controller.loaded || controller.busy || bound || !controller.canFocusTextRow) return
        const group = current.display_category || current.group_id
        if (category === "land" && group && controller.selectedGroupId !== group) {
            controller.selectThreeColumnCategory(group)
            return
        }
        controller.selectThreeColumnSlot(slotId)
    }
    function choose(index) {
        if (index < 0 || index >= shownRows.count || !controller.canFocusTextRow || passing) return
        currentId = shownRows.get(index).row.id
        syncRow()
    }
    function activate() {
        if (!initialized) return
        Shell.patchDeskActive = activeDesk
        if (activeDesk) Qt.callLater(syncRow)
        else {
            Shell.tools.patchPlayer.clear()
            setup.close()
        }
    }
    onActiveDeskChanged: activate()
    Component.onCompleted: { initialized = true; activate() }
    Component.onDestruction: if (activeDesk) Shell.patchDeskActive = false
    onCurrentIdChanged: {
        if (activeDesk) controller.pauseAudio()
        Shell.tools.patchPlayer.clear()
        Qt.callLater(syncRow)
        Qt.callLater(function() {
            if (position >= 0) choices.positionViewAtIndex(position, ListView.Contain)
        })
    }
    Connections {
        target: desk.shownRows
        function onCountChanged() { Qt.callLater(desk.syncRow) }
    }
    Connections {
        target: desk.controller
        function onStateChanged() { if (desk.activeDesk && !desk.bound) Qt.callLater(desk.syncRow) }
        function onSelectionGuardChanged() { if (desk.activeDesk && !desk.bound) Qt.callLater(desk.syncRow) }
        function onPatchTrackChanged(id) { desk.trackChanged(id) }
    }
    component Line: Text {
        textFormat: Text.PlainText
        font.pixelSize: Shell.theme.fontBody
        color: Shell.theme.text
        elide: Text.ElideRight
        Layout.minimumWidth: 0
        ToolTip.visible: truncated && tip.hovered
        ToolTip.text: text
        ToolTip.delay: 500
        HoverHandler { id: tip }
    }

    ProductionDialogs {
        id: dialogs
        anchors.fill: parent
        controller: desk.controller
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: Shell.theme.spaceSm
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: top.implicitHeight + 22
            radius: Shell.theme.radiusMd
            border.color: Shell.theme.border
            color: Shell.theme.surface
            RowLayout {
                id: top
                anchors.fill: parent
                anchors.margins: 11
                spacing: 12
                Line { text: qsTr("当前说话人"); visible: !desk.compact; color: Shell.theme.textSecondary }
                FxComboBox {
                    objectName: "patchSpeaker"
                    Layout.preferredWidth: Math.min(170, desk.width * 0.23)
                    elideOptions: true
                    model: desk.speakers.map(row => row.name)
                    currentIndex: desk.speakers.findIndex(row => row.id === desk.speakerId)
                    label: currentIndex >= 0 ? model[currentIndex] : qsTr("读取说话人…")
                    enabled: desk.canChooseSpeaker && desk.speakers.length > 1
                    onActivated: index => Shell.infer.selectProductionSpeaker(desk.speakers[index].id)
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 3
                    Line {
                        objectName: "patchSpeakerStatus"
                        Layout.fillWidth: true
                        font.weight: Font.DemiBold
                        text: (Shell.infer.productionModelVersion || qsTr("未选版本")) + "  ·  "
                              + (Shell.infer.modelsReady ? qsTr("模型已配置") : qsTr("模型未就绪"))
                    }
                    Line {
                        Layout.fillWidth: true
                        font.pixelSize: Shell.theme.fontCaption
                        color: Shell.theme.textSecondary
                        text: desk.controller.airGenerationRestriction || qsTr("参考音") + "  " + (Shell.infer.referenceName || qsTr("未选择"))
                              + (Shell.infer.productionGenerationHint ? "   ·   " + Shell.infer.productionGenerationHint : "")
                    }
                }
                PrimaryButton {
                    objectName: "patchConfigure"
                    label: qsTr("说话人与模型配置")
                    onActivated: desk.openModels()
                }
            }
        }
        Line {
            Layout.fillWidth: true
            visible: !!text
            color: Shell.theme.failure
            text: desk.controller.textSaveError || desk.controller.errorLabel || Shell.tools.patchPlayer.lastErrorDetail
                  || Shell.workspaceError || ""
        }
        Rectangle {
            visible: !desk.shownRows.count
            objectName: "patchNoPending"
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: Shell.theme.radiusMd
            color: Shell.theme.surface
            border.color: Shell.theme.border
            Line {
                anchors.centerIn: parent
                width: parent.width - 32
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                text: desk.flowPage.reviewCount
                      ? qsTr("暂无待制作音频。还有 %1 项需回到核对差异确认对应。").arg(desk.flowPage.reviewCount)
                      : qsTr("暂无待制作音频，可继续校对与打包。")
                color: Shell.theme.textSecondary
            }
        }
        RowLayout {
            visible: desk.shownRows.count > 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: Shell.theme.spaceMd
            Flickable {
                id: editScroll
                Layout.fillHeight: true
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                clip: true
                // Isolate nested text clipping when the software renderer restores a short viewport.
                layer.enabled: contentHeight > height && GraphicsInfo.api === GraphicsInfo.Software
                boundsBehavior: Flickable.StopAtBounds
                contentWidth: width
                contentHeight: editor.implicitHeight
                ScrollBar.vertical: VScrollBar {}
                ColumnLayout {
                    id: editor
                    width: editScroll.width - (editScroll.contentHeight > editScroll.height ? 10 : 0)
                    spacing: 8
                    RowLayout {
                        id: rowActions
                        Layout.fillWidth: true
                        Line {
                            Layout.fillWidth: true
                            text: !desk.current ? "" : desk.hasSource && !desk.current.can_pass
                                ? qsTr("只读预览  ·  ") + (desk.current.silence_path ? qsTr("0.1 秒静音占位") : desk.current.source)
                                : desk.current.reason || desk.labels[desk.flowPage.rowStatus(desk.current)] || ""
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                            elide: Text.ElideMiddle
                        }
                        FxButton {
                            objectName: "patchCompareSource"
                            visible: !desk.hasSource && !!desk.sourcePath
                            label: desk.comparison.playing && desk.comparison.currentItemId === desk.sourcePath
                                  ? qsTr("暂停原音") : qsTr("试听原音")
                            compact: desk.compact
                            onActivated: {
                                desk.controller.pauseAudio()
                                if (desk.comparison.currentItemId === desk.sourcePath) desk.comparison.toggle()
                                else {
                                    desk.comparison.load(desk.sourcePath, desk.sourcePath, 0)
                                    desk.comparison.play()
                                }
                            }
                        }
                        FxButton {
                            objectName: "patchUseSource"
                            visible: desk.hasSource && !(desk.current.invalid && desk.current.silence_path)
                            compact: desk.compact
                            label: desk.current && desk.current.status === "silence" ? qsTr("静音入轨") : qsTr("来源入轨")
                            enabled: !desk.flowPage.busy && desk.bound && !desk.controller.selectionLocked && desk.controller.audioDirectoryPreview
                                     && desk.controller.audioReady
                            onActivated: {
                                if (desk.current.status === "silence") desk.adoptSilence(desk.currentId, desk.speakerId)
                                else adoptDialog.confirmSource()
                            }
                        }
                        PrimaryButton {
                            objectName: "patchPass"
                            label: desk.passing ? qsTr("写入中…") : qsTr("通过")
                            enabled: !desk.flowPage.busy && desk.bound && !!desk.current.can_pass
                                     && !desk.controller.selectionLocked && desk.controller.trackGainSettled
                                     && (!desk.current.track_path || desk.controller.canEditAudio)
                            onActivated: desk.flowPage.request("pass", {slot:desk.currentId, revision:desk.current.revision || ""})
                        }
                    }
                    AirProductionStage {
                        id: stage
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.max(504, editScroll.height - rowActions.implicitHeight - editor.spacing)
                        enabled: !desk.passing
                        patchDesk: true
                        fillHeight: true
                        controller: desk.controller
                        dialogs: dialogs
                        slot: desk.bound ? ({itemId:desk.slotId, sourceRow:desk.controller.selectedRow,
                            audioStatus:desk.controller.audioReady && !desk.controller.audioDirectoryPreview ? "not_exported" : "not_generated",
                            description:desk.labels[desk.flowPage.rowStatus(desk.current)] || ""}) : null
                        ordinal: desk.position + 1
                        total: desk.shownRows.count
                        canPrevious: desk.position > 0
                        canNext: desk.position + 1 < total
                        onPreviousRequested: desk.choose(desk.position - 1)
                        onNextRequested: desk.choose(desk.position + 1)
                        onConfigureRequested: desk.openModels()
                    }
                }
            }
            Rectangle {
                Layout.fillHeight: true
                Layout.preferredWidth: Math.max(188, desk.width * 0.32)
                radius: Shell.theme.radiusMd
                color: Shell.theme.surface
                border.color: Shell.theme.border
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: Shell.theme.spaceSm
                    spacing: 8
                    Line {
                        objectName: "patchTodoCount"
                        Layout.fillWidth: true
                        text: qsTr("待制作  %1").arg(desk.shownRows.count)
                        font.weight: Font.DemiBold
                    }
                    ListView {
                        id: choices
                        objectName: "patchDeskList"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        model: desk.shownRows
                        boundsBehavior: Flickable.StopAtBounds
                        ScrollBar.vertical: VScrollBar {}
                        delegate: ItemDelegate {
                            id: choice
                            required property int index
                            required property var row
                            enabled: !desk.passing
                            readonly property bool selected: row.id === desk.currentId
                            objectName: "patchSlot_" + row.id
                            width: choices.width - (choices.contentHeight > choices.height ? 10 : 0)
                            height: 42
                            padding: 8
                            onClicked: desk.choose(index)
                            background: Rectangle {
                                color: choice.selected ? Shell.theme.tint : choice.hovered ? Shell.theme.hover : "transparent"
                                radius: Shell.theme.radiusSm
                                Rectangle {
                                    width: 2; height: parent.height * 0.6
                                    anchors.verticalCenter: parent.verticalCenter
                                    color: Shell.theme.accent
                                    visible: choice.selected
                                }
                            }
                            contentItem: RowLayout {
                                Line {
                                    Layout.fillWidth: true
                                    text: choice.row.name
                                    elide: Text.ElideMiddle
                                    font.weight: choice.selected ? Font.DemiBold : Font.Normal
                                }
                                Line {
                                    text: desk.labels[desk.flowPage.rowStatus(choice.row)] || qsTr("待制作")
                                    font.pixelSize: Shell.theme.fontCaption
                                    color: choice.row.can_pass ? Shell.theme.accentText : Shell.theme.textSecondary
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    FxDialog {
        id: adoptDialog
        property var targetSlot: ({})
        property string source: ""
        function confirmSource() {
            source = desk.sourcePath
            if (desk.category === "air") {
                targetSlot = desk.controller.airManualTarget(desk.slotId)
                if (!targetSlot.item_id) return
            }
            open()
        }
        onEscapePressed: close()
        onClosed: targetSlot = ({})
        title: qsTr("将来源音频导入当前音轨？")
        description: qsTr("将按项目的音轨处理设置导入，可继续剪辑。若只需沿用原文件，无须入轨。")
        actions: [
            FxButton { label: qsTr("取消"); onActivated: adoptDialog.close() },
            PrimaryButton {
                objectName: "patchAdoptSourceConfirm"
                label: qsTr("导入音轨")
                enabled: desk.bound && desk.hasSource && desk.sourcePath === adoptDialog.source
                         && (desk.category !== "air" || desk.slotId === adoptDialog.targetSlot.item_id)
                         && !desk.controller.selectionLocked
                         && desk.controller.audioDirectoryPreview && desk.controller.audioReady
                onActivated: {
                    Shell.tools.patchPlayer.clear()
                    desk.controller.importAudio(adoptDialog.source, false, adoptDialog.targetSlot)
                    adoptDialog.close()
                }
            }
        ]
    }

    FxDialog {
        id: setup
        objectName: "patchSpeakerSetup"
        title: qsTr("说话人与模型配置")
        width: Math.min(810, Overlay.overlay.width - 36)
        height: Math.min(500, Overlay.overlay.height - 36)
        onClosed: Shell.infer.cardPreview.stop()
        Loader {
            id: setupBody
            Layout.fillWidth: true
            Layout.fillHeight: true
            active: setup.visible
            sourceComponent: Flickable {
                id: setupScroll
                clip: true
                contentWidth: width
                contentHeight: options.implicitHeight
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: VScrollBar {}
                GridLayout {
                    id: options
                    width: setupScroll.width - 12
                    columns: width >= 600 ? 2 : 1
                    columnSpacing: 24
                    rowSpacing: 14
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 360
                        Layout.alignment: Qt.AlignTop
                        spacing: 10
                        RowLayout {
                            Layout.fillWidth: true
                            FxComboBox {
                                objectName: "patchSetupSpeaker"
                                Layout.fillWidth: true
                                elideOptions: true
                                model: desk.speakers.map(row => row.name)
                                currentIndex: desk.speakers.findIndex(row => row.id === desk.speakerId)
                                label: currentIndex >= 0 ? model[currentIndex] : qsTr("读取说话人…")
                                enabled: desk.canChooseSpeaker && desk.speakers.length > 1
                                onActivated: index => Shell.infer.selectProductionSpeaker(desk.speakers[index].id)
                            }
                            FxButton {
                                objectName: "patchPreselectVersion"
                                label: Shell.infer.productionModelVersion || qsTr("选择版本")
                                enabled: desk.canChooseSpeaker
                                onActivated: Shell.showSpeakerPreselection(desk.speakerId)
                            }
                        }
                        WorkflowModelPair {
                            objectName: "patchModelPair"
                            Layout.fillWidth: true
                            editor: desk.modelEditor
                            speakerId: desk.speakerId
                            version: Shell.infer.productionModelVersion
                            ready: desk.activeDesk && desk.speakerReady
                        }
                        Line {
                            Layout.fillWidth: true
                            color: Shell.theme.textSecondary
                            text: Shell.infer.productionModelLabel || qsTr("尚未配置模型")
                            font.pixelSize: Shell.theme.fontCaption
                            wrapMode: Text.Wrap
                        }
                        Line {
                            Layout.fillWidth: true
                            visible: !!text
                            color: Shell.theme.failure
                            text: Shell.infer.externalModelError || Shell.infer.errorLabel || Shell.infer.modelSelectionError
                            wrapMode: Text.Wrap
                        }
                    }
                    ColumnLayout {
                        id: reference
                        property int draftCard: -1
                        property int draftRef: -1
                        readonly property string owner: desk.speakerId + "/" + Shell.infer.productionModelVersion
                        onOwnerChanged: { draftCard = -1; draftRef = -1 }
                        Connections {
                            target: Shell.infer
                            function onCardsChanged() { reference.draftCard = -1 }
                        }
                        Layout.fillWidth: true
                        Layout.preferredWidth: 320
                        Layout.alignment: Qt.AlignTop
                        spacing: 10
                        RowLayout {
                            Layout.fillWidth: true
                            Line {
                                Layout.fillWidth: true
                                text: qsTr("当前说话人参考卡")
                                font.weight: Font.DemiBold
                            }
                            FxButton {
                                objectName: "patchReferenceManager"
                                label: qsTr("参考卡设置")
                                enabled: desk.canChooseSpeaker
                                onActivated: Shell.infer.openReferenceManager()
                            }
                        }
                        FxComboBox {
                            id: cardChoice
                            objectName: "patchReference"
                            Layout.fillWidth: true
                            model: Shell.infer.cardNames.slice(1)
                            currentIndex: reference.draftCard >= 0 ? reference.draftCard : Shell.infer.selectedCard
                            elideOptions: true
                            label: currentIndex >= 0 ? model[currentIndex] : model.length ? qsTr("选择参考卡") : qsTr("暂无参考卡")
                            enabled: desk.canChooseSpeaker && model.length > 0
                            onActivated: index => { reference.draftCard = index; reference.draftRef = -1 }
                        }
                        Line {
                            Layout.fillWidth: true
                            text: Shell.infer.hasReference ? Shell.infer.referenceName + "  ·  " + Shell.infer.referenceLanguage
                                                          : qsTr("可添加参考卡，或从已打标样本中选择。")
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                        }
                        Line {
                            Layout.fillWidth: true
                            visible: !!text
                            text: Shell.infer.referenceText
                            maximumLineCount: 4
                            wrapMode: Text.Wrap
                        }
                        ListView {
                            id: refList
                            visible: count > 0
                            Layout.fillWidth: true
                            Layout.preferredHeight: Math.min(96, 32 * count)
                            model: Shell.infer.refs
                            clip: true
                            ScrollBar.vertical: VScrollBar {}
                            delegate: ItemDelegate {
                                required property int index
                                required property string nameLabel
                                required property string textLabel
                                width: refList.width - 9
                                height: 32
                                text: nameLabel + "   " + textLabel
                                highlighted: (reference.draftRef >= 0 ? reference.draftRef : Shell.infer.selectedRef) === index
                                onClicked: { reference.draftRef = index; reference.draftCard = -1 }
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            FxButton {
                                visible: Shell.infer.hasCard
                                label: Shell.infer.cardPreview.playing ? qsTr("停止试听") : qsTr("试听参考")
                                onActivated: Shell.infer.toggleCardPreview()
                            }
                            FxButton {
                                label: qsTr("保存参考选择")
                                enabled: desk.canChooseSpeaker && (reference.draftCard >= 0 || reference.draftRef >= 0
                                                                 || Shell.infer.canSaveSynthesis)
                                onActivated: {
                                    if (reference.draftCard >= 0) {
                                        desk.commitCard = true
                                        Shell.infer.selectCard(reference.draftCard)
                                    } else {
                                        if (reference.draftRef >= 0) Shell.infer.selectRef(reference.draftRef)
                                        reference.draftRef = -1
                                        Shell.infer.saveSynthesis()
                                    }
                                }
                            }
                        }
                        Line {
                            Layout.fillWidth: true
                            text: Shell.infer.synthesisErrorLabel || Shell.infer.productionGenerationHint
                            visible: !!text
                            color: Shell.theme.accentText
                            wrapMode: Text.Wrap
                        }
                    }
                }
            }
        }
        actions: [
            FxButton {
                objectName: "patchVisitTraining"
                label: qsTr("进入训练工作流")
                enabled: !Shell.infer.synthesisDirty && !Shell.infer.productionSpeakerPending
                onActivated: { setup.close(); Shell.openPatchWorkflow() }
            },
            PrimaryButton {
                objectName: "patchConfigClose"
                label: qsTr("返回制作台")
                onActivated: setup.close()
            }
        ]
        Connections {
            target: Shell.infer
            function onExternalModelCommitted() { if (setup.visible) setup.close() }
        }
    }
}
