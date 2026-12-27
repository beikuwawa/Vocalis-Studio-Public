import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: stage
    objectName: "airProductionStage"
    required property var controller
    required property var dialogs
    required property var slot
    required property int ordinal
    required property int total
    required property bool canPrevious
    required property bool canNext
    property bool choosingLyrics: false
    property bool patchDesk: false
    signal configureRequested()
    // 卡面随父高度撑满；默认关闭，其它调用方保持原固定高度
    property bool fillHeight: false
    readonly property bool hasAudioSelection: currentTrack.hasSelection
    signal previousRequested()
    signal nextRequested()

    readonly property string itemKey: slot && slot.itemId === controller.selectedItemId ? slot.itemId : ""
    readonly property string draftKey: itemKey || (controller.hasUnsavedText ? controller.selectedItemId : "")
    readonly property string trackKey: itemKey || (currentTrack.hasSelection ? controller.selectedItemId : "")
    readonly property bool killEffect: !!itemKey && slot.groupId === "air_kill_effects"
    readonly property string failureId: itemKey && slot.manualRecovery ? slot.manualRecovery.failure_id || "" : ""
    readonly property bool ownsTask: !!itemKey && controller.generationItemId === itemKey
            && controller.generationLabel !== ""
    readonly property bool failed: ownsTask && controller.generationPhase === "failed"
    property int lastOrdinal: -1
    property real entryOffset: 0
    implicitWidth: 550
    // 卡面铺满本栏宽度（两栏按 61/39 分配，卡面不再留居中空白）
    readonly property real cardWidth: width
    // 撑满模式不把宽度当高度基准，避免把页面隐式高度撑大
    implicitHeight: stage.fillHeight ? 0 : Math.max(cardWidth, stageContent.implicitHeight + 2 * Shell.theme.spaceMd)

    function revealSelection() {
        if (!itemKey) return
        if (lastOrdinal >= 0 && Shell.theme.animationsEnabled && visible) {
            changeEntry.stop()
            entryOffset = ordinal < lastOrdinal ? -10 : 10
            changeEntry.restart()
        }
        lastOrdinal = ordinal
    }
    onItemKeyChanged: Qt.callLater(revealSelection)
    NumberAnimation {
        id: changeEntry
        target: stage
        property: "entryOffset"
        to: 0
        duration: Shell.theme.durationFast
        easing.type: Easing.OutCubic
    }
    component Arrow: FxButton {
        tier: "icon"
        width: 24
        height: 24
        Layout.alignment: Qt.AlignVCenter
    }
    Rectangle {
        id: card
        objectName: "airProductionStageCard"
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        // 撑满父高；内容超出时自身裁切，避免压到卡外
        height: stage.fillHeight ? stage.height : stage.implicitHeight
        clip: true
        color: Shell.theme.surface
        border.color: Shell.theme.border
        radius: Shell.theme.radiusLg
    }

    Item {
        id: viewport
        parent: card
        anchors.fill: parent
        anchors.margins: Shell.theme.spaceMd
        ColumnLayout {
            id: stageContent
            width: viewport.width
            height: viewport.height
            spacing: Shell.theme.spaceSm
            transform: Translate { x: stage.entryOffset }
            opacity: 1 - Math.abs(stage.entryOffset) * 0.025
            RowLayout {
                id: stageHeader
                Layout.fillWidth: true
                Text {
                    objectName: "airStagePosition"
                    text: stage.itemKey && stage.ordinal > 0 ? stage.ordinal + " / " + stage.total : ""
                    color: Shell.theme.accentText
                    font.pixelSize: Shell.theme.fontCaption
                    font.weight: Font.DemiBold
                }
                Text {
                    objectName: "airStageTitle"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: stage.draftKey || stage.trackKey ? stage.controller.selectedFilename : stage.controller.emptyLabel
                    textFormat: Text.PlainText
                    elide: Text.ElideMiddle
                    font.pixelSize: Shell.theme.fontSubtitle
                    font.weight: Font.DemiBold
                    color: Shell.theme.text
                    ToolTip.visible: titleHover.hovered && truncated
                    ToolTip.text: text
                    HoverHandler { id: titleHover }
                }
                AudioStatusBadge {
                    objectName: "airStageStatus"
                    visible: !stage.patchDesk && !!stage.itemKey && !stage.failureId
                    audioStatus: stage.itemKey ? stage.slot.audioStatus || "" : ""
                }
                Text {
                    visible: !!stage.failureId
                    text: I18n.text("production.generation.needs_manual")
                    color: Shell.theme.warning
                    font.pixelSize: Shell.theme.fontCaption
                }
                // 上一条/下一条：24×24 图标按钮，放在卡头右侧
                Arrow {
                    id: previous
                    objectName: "airPreviousSlot"
                    label: "‹"
                    Accessible.name: qsTr("上一条")
                    enabled: stage.canPrevious && stage.controller.canFocusTextRow
                    onActivated: stage.previousRequested()
                }
                Arrow {
                    id: next
                    objectName: "airNextSlot"
                    label: "›"
                    Accessible.name: qsTr("下一条")
                    enabled: stage.canNext && stage.controller.canFocusTextRow
                    onActivated: stage.nextRequested()
                }
            }
            // 当前台词表与路径放在卡头下（11px）
            ColumnLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: visible ? implicitHeight : 0
                // 矮卡时让位给台词框与操作按钮
                visible: !stage.patchDesk && (!stage.fillHeight || stage.height > 340)
                spacing: 2
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Text { text: I18n.text("lyrics.selection.current"); color: Shell.theme.textSecondary; font.pixelSize: 11 }
                    Text {
                        Layout.fillWidth: true
                        text: stage.controller.lyricsCurrent.name || I18n.text(stage.controller.lyricsCurrent.builtin
                            ? "lyrics.selection.builtin" : "lyrics.selection.project_saved")
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        font.pixelSize: 11
                        font.weight: Font.DemiBold
                        color: Shell.theme.text
                    }
                    Text {
                        visible: stage.controller.hasUnsavedText
                        text: I18n.text("lyrics.selection.dirty")
                        color: Shell.theme.accentText
                        font.pixelSize: 11
                    }
                }
                Text {
                    Layout.fillWidth: true
                    visible: text !== ""
                    text: stage.controller.lyricsStatus !== "" ? stage.controller.lyricsStatus : stage.controller.lyricsPath
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 11
                    elide: Text.ElideMiddle
                    ToolTip.visible: lyricsPathHover.hovered && truncated
                    ToolTip.text: stage.controller.lyricsPath
                    HoverHandler { id: lyricsPathHover }
                }
            }
            CurrentTrackEditor {
                id: currentTrack
                objectName: "airStageCurrentTrack"
                Layout.fillWidth: true
                // 台词框固定高度后，音频槽区吃掉剩余高度（占位文字垂直居中）
                Layout.fillHeight: stage.fillHeight
                Layout.preferredHeight: implicitHeight
                Layout.minimumHeight: stage.height < 360 ? 72 : 140
                visible: !!stage.trackKey
                controller: stage.controller
                inAirProductionStage: true
                compactAirEditor: true
                collapsible: false
                allowDeskTransfer: !stage.patchDesk
                showTrackGain: true
                showGeneration: false
                waveformHeight: stage.hasAudioSelection
                              ? (stage.fillHeight && stage.height < 420 ? 96 : Math.max(118, Math.min(420, stage.height * 0.42)))
                              : Math.max(80, Math.min(420, stage.height - 330))
                onImportRequested: stage.dialogs.openSlotAudio(stage.trackKey)
                onCopyRequested: stage.dialogs.copyAudio.open()
                DropArea {
                    id: fileDrop
                    objectName: "airRowDrop"
                    anchors.fill: parent
                    enabled: !!stage.itemKey && !stage.controller.selectionLocked
                    keys: ["text/uri-list"]
                    onEntered: function(drag) {
                        if (drag.hasUrls && drag.urls.length === 1 && (drag.supportedActions & Qt.CopyAction)
                                && (stage.controller.category === "land"
                                    ? stage.controller.acceptsLandDrop(stage.itemKey, drag.urls[0])
                                    : stage.controller.acceptsAirDrop(drag.urls[0]))) drag.accept(Qt.CopyAction)
                        else drag.accepted = false
                    }
                    onDropped: function(drop) {
                        if (drop.hasUrls && drop.urls.length === 1 && (drop.supportedActions & Qt.CopyAction)
                                && (stage.controller.category === "land"
                                    ? stage.controller.dropLandRow(stage.itemKey, drop.urls[0])
                                    : stage.controller.dropAirRow(stage.itemKey, drop.urls[0]))) drop.accept(Qt.CopyAction)
                        else drop.accepted = false
                    }
                    Rectangle {
                        anchors.fill: parent
                        visible: fileDrop.containsDrag
                        color: "transparent"
                        border.color: Shell.theme.accent
                        border.width: 2
                        radius: Shell.theme.radiusMd
                    }
                }
            }
            Text {
                Layout.fillWidth: true
                visible: !!text && (!stage.fillHeight || stage.height > 360)
                text: stage.itemKey ? stage.slot.description || "" : ""
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                font.pixelSize: Shell.theme.fontCaption
                color: Shell.theme.textSecondary
            }
            ProductionLineEdit {
                controller: stage.controller
                draftKey: stage.draftKey
                choosingLyrics: stage.choosingLyrics
                patchDesk: stage.patchDesk
                killEffect: stage.killEffect
                objectName: "landTextDraft"
                Layout.fillWidth: true
                // 台词框固定约 96px（窄窗不低于 70），其余高度留给音频槽区
                Layout.fillHeight: false
                Layout.minimumHeight: 70
                Layout.preferredHeight: 96
                visible: !!stage.draftKey
                placeholderText: stage.killEffect ? qsTr("生成文本（预留）") : stage.patchDesk ? qsTr("输入生成文本") : ""
            }
            Flow {
                Layout.fillWidth: true
                visible: !!stage.itemKey
                spacing: 8
                FxButton {
                    objectName: "landRowGenerate"
                    visible: !stage.killEffect
                    compact: true
                    height: 34
                    width: implicitWidth + 8
                    label: I18n.text(stage.controller.generating && stage.itemKey === stage.controller.generatingItemId
                                     ? "land.audio.generating"
                                     : stage.slot && ["not_exported", "exported"].includes(stage.slot.audioStatus)
                                       ? "land.audio.confirm_action" : "land.audio.generate")
                    enabled: !!stage.itemKey && !stage.controller.airGenerationRestriction
                             && (stage.patchDesk || Shell.infer.productionGenerationAllowed) && !stage.controller.audioBusy
                             && !stage.controller.generating && stage.controller.textDraft.trim() !== ""
                    onActivated: {
                        if (stage.patchDesk && !Shell.infer.productionGenerationAllowed) stage.configureRequested()
                        else stage.controller.generateRow(stage.slot.sourceRow)
                    }
                }
                FxButton {
                    visible: stage.patchDesk
                    compact: true
                    height: 34
                    width: implicitWidth + 8
                    label: stage.controller.hasUnsavedText ? qsTr("保存台词 · 未保存") : qsTr("保存台词")
                    enabled: stage.controller.canSaveText || !!stage.controller.textSaveError
                    onActivated: stage.controller.textSaveError ? stage.controller.retryTextSave() : stage.controller.saveText()
                }
                FxButton {
                    objectName: "airStageImport"
                    compact: true
                    height: 34
                    width: implicitWidth + 8
                    label: stage.killEffect ? (stage.slot.hasAudio ? qsTr("替换 WAV") : qsTr("导入 WAV")) : I18n.text("land.audio.import")
                    enabled: !!stage.itemKey && !stage.controller.selectionLocked && !stage.controller.audioBusy
                    onActivated: stage.dialogs.openSlotAudio(stage.itemKey)
                }
                FxButton {
                    objectName: "airRowExport"
                    visible: !stage.patchDesk
                    compact: true
                    height: 34
                    width: implicitWidth + 8
                    label: I18n.text(stage.slot && stage.slot.audioStatus === "not_exported" && stage.slot.hasPreviousFormal
                                     ? "production.audio_status.re_export" : "tools.clip.export_column")
                    enabled: !!stage.itemKey && !stage.controller.selectionLocked && !stage.controller.exportBusy
                             && !stage.controller.exporting && stage.controller.audioReady && !stage.controller.audioDirectoryPreview
                    onActivated: stage.controller.exportAirRow(stage.itemKey)
                }
                FxButton {
                    objectName: "airRowManualRecovery"
                    compact: true
                    visible: !!stage.failureId || stage.controller.canManualRecovery
                    label: I18n.text("production.series.manual_action")
                    onActivated: {
                        if (stage.failureId) stage.controller.openAirRowRecovery(stage.itemKey, stage.failureId)
                        else stage.controller.openManualRecovery()
                    }
                }
                FxButton {
                    objectName: "airKillRemove"
                    compact: true
                    visible: stage.killEffect
                    enabled: !stage.controller.selectionLocked
                    label: qsTr("移除")
                    onActivated: stage.dialogs.removeKillEffect(stage.itemKey)
                }
            }
            RowLayout {
                Layout.fillWidth: true
                visible: stage.ownsTask && (stage.controller.generationRunning || stage.failed)
                Text {
                    Layout.fillWidth: true
                    text: stage.failed ? stage.controller.generationError : stage.controller.generationStageLabel
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    color: stage.failed ? Shell.theme.danger : Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontCaption
                }
                FxProgressBar {
                    Layout.preferredWidth: Math.min(145, viewport.width / 3)
                    visible: active
                    active: stage.ownsTask && stage.controller.generationRunning
                    indeterminate: stage.controller.generationProgress < 0
                    value: Math.max(0, stage.controller.generationProgress)
                }
                FxButton {
                    objectName: "productionRowRetry"
                    compact: true
                    visible: stage.failed
                    enabled: !stage.controller.airGenerationRestriction && Shell.infer.productionGenerationAllowed
                             && !stage.controller.generating && !stage.controller.generationRunning
                    label: I18n.text("settings.retry")
                    onActivated: stage.controller.retryGeneration(stage.itemKey)
                }
            }
            Text {
                Layout.fillWidth: true
                visible: !!text
                text: stage.slot && stage.slot.audioStatus === "not_exported" && stage.slot.hasPreviousFormal
                      ? I18n.text("production.audio_status.previous_formal") : ""
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                font.pixelSize: Shell.theme.fontCaption
                color: Shell.theme.warning
            }
        }
    }
}
