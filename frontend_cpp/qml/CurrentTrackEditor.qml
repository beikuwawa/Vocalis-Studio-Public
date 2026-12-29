// Shared current-track editor: the same waveform, selection and controller actions.
// Dialog ownership stays with each workbench; no audio backend is created here.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: editor
    objectName: "landCurrentTrack"
    required property var controller
    property bool collapsible: true
    property bool showGeneration: true
    property bool compactAirEditor: false
    property bool showLandTools: false
    property bool showTrackGain: false
    property bool allowDeskTransfer: false
    property bool inAirProductionStage: false
    readonly property bool separateStageGain: inAirProductionStage && width < 580
    property real waveformHeight: 100
    property Component filenameMarker
    property string slotNote: ""
    signal collapseRequested()
    signal importRequested()
    signal copyRequested()
    readonly property bool hasSelection: waveArea.hasSel
    implicitHeight: inAirProductionStage ? headerRow.implicitHeight + trackBody.implicitHeight + 14 : 0
    color: Shell.theme.surface
    // Handle keys only inside the expanded editor. A focused button retains its
    // normal Enter action, and a text field elsewhere retains its own undo.
    Keys.onPressed: function(event) {
        if (!compactAirEditor || !visible) return
        if (event.matches(StandardKey.Undo) && undoAction.enabled) {
            if (!event.isAutoRepeat) undoAction.activated()
        } else if (waveArea.activeFocus && (event.modifiers & ~Qt.KeypadModifier) === Qt.NoModifier) {
            if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && keepAction.enabled) {
                if (!event.isAutoRepeat) keepAction.activated()
            } else if (event.key === Qt.Key_Delete && removeAction.enabled) {
                if (!event.isAutoRepeat) removeAction.activated()
            } else if (event.key === Qt.Key_Escape && waveArea.hasSel) {
                waveArea.hasSel = false
            } else return
        } else return
        event.accepted = true
    }
    component RowAction: Rectangle {
        id: action
        property string label
        property string keyHint: ""
        signal activated()
        implicitWidth: Math.max(48, actionLabel.implicitWidth + 20)
        implicitHeight: 28
        radius: 6
        color: enabled ? (actionMouse.containsPress ? Shell.theme.tint : Shell.theme.elevated) : Shell.theme.surfaceAlt
        border.width: activeFocus ? 2 : 1
        border.color: activeFocus ? Shell.theme.focusRing : Shell.theme.borderStrong
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: label
        Text {
            id: actionLabel
            anchors.fill: parent
            anchors.margins: 5
            text: action.label
            textFormat: Text.PlainText
            color: action.enabled ? Shell.theme.text : Shell.theme.textDisabled
            font.pixelSize: 12
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        ToolTip.visible: actionMouse.containsMouse
        ToolTip.text: keyHint ? label + " (" + keyHint + ")" : label
        Keys.onPressed: function(event) {
            if (event.modifiers & (Qt.ControlModifier | Qt.ShiftModifier)) return
            if (action.enabled && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space)) {
                action.activated()
                event.accepted = true
            }
        }
        MouseArea {
            id: actionMouse
            anchors.fill: parent
            enabled: action.enabled
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: function(mouse) {
                if (mouse.modifiers & (Qt.ControlModifier | Qt.ShiftModifier)) return
                action.forceActiveFocus()
                action.activated()
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.topMargin: 5
        spacing: 5
        RowLayout {
            id: headerRow
            Layout.fillWidth: true
            spacing: 8
            Text { text: I18n.language !== "" ? I18n.text("land.audio.current") : ""; color: Shell.theme.text; font.pixelSize: 13; font.weight: Font.DemiBold }
            Rectangle {
                id: dragHandle
                objectName: "deskTrackDragHandle"
                visible: editor.allowDeskTransfer
                enabled: editor.controller.audioReady && editor.controller.trackGainSettled
                         && !editor.controller.audioBusy && !editor.controller.selectionLocked
                implicitWidth: handleText.implicitWidth + 14
                implicitHeight: 24
                radius: Shell.theme.radiusSm
                color: handleHover.hovered && enabled ? Shell.theme.tint : Shell.theme.surfaceAlt
                border.color: Shell.theme.border
                opacity: enabled ? 1 : 0.45
                Text {
                    id: handleText
                    anchors.centerIn: parent
                    text: qsTr("⠿  拖出")
                    color: Shell.theme.textSecondary
                    font.pixelSize: 12
                }
                Accessible.name: qsTr("拖出当前音轨到音频调度台")
                HoverHandler { id: handleHover; cursorShape: Qt.OpenHandCursor }
                ToolTip.visible: enabled && handleHover.hovered
                ToolTip.text: qsTr("拖到音频调度台的素材暂存")
                DeskSlotTransfer {
                    anchors.fill: parent
                    controller: editor.controller
                    itemId: editor.controller.selectedItemId
                }
            }
            Text {
                objectName: "toolTrackFormat"
                visible: editor.controller.toolsWorkflow && text !== ""
                text: editor.controller.toolsWorkflow ? editor.controller.audioFormatLabel : ""
                color: Shell.theme.textSecondary; font.pixelSize: 11
            }
            Loader {
                active: !!editor.filenameMarker
                visible: active && item && item.visible
                sourceComponent: editor.filenameMarker
            }
            Text {
                id: currentFilename
                objectName: "currentTrackFilename"
                text: editor.controller.selectedFilename
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: 12
                Layout.fillWidth: true
                elide: Text.ElideMiddle
                DeskSlotTransfer {
                    anchors.fill: parent
                    controller: editor.controller
                    itemId: editor.controller.selectedItemId
                    enabled: editor.allowDeskTransfer && editor.controller.hasSelection && !editor.controller.selectionLocked
                    dragEnabled: !editor.inAirProductionStage && dragHandle.enabled
                }
                HoverHandler {
                    id: nameHover
                    enabled: editor.allowDeskTransfer && !editor.inAirProductionStage && dragHandle.enabled
                    cursorShape: Qt.OpenHandCursor
                }
                ToolTip.visible: nameHover.hovered
                ToolTip.text: qsTr("拖到音频调度台的素材暂存")
            }
            Text { visible: !editor.controller.toolsWorkflow; text: editor.controller.audioDurationLabel; color: Shell.theme.textSecondary; font.pixelSize: 11 }
            RowAction { label: I18n.text("workbench.recovery.retry"); visible: editor.controller.canRetryAudio; onActivated: editor.controller.retryAudio() }
            RowAction { label: I18n.text("workbench.recovery.manual"); visible: editor.controller.canManualRecovery && !editor.inAirProductionStage; onActivated: editor.controller.openManualRecovery() }
            RowAction { label: I18n.language !== "" ? I18n.text("land.audio.collapse") : ""; enabled: !waveArea.hasSel; visible: editor.collapsible && !editor.compactAirEditor; onActivated: editor.collapseRequested() }
            RowAction {
                visible: editor.showLandTools
                label: I18n.text("workbench.more")
                onActivated: landTools.open()
                Menu {
                    id: landTools
                    y: parent.height
                    MenuItem {
                        text: I18n.text("land.audio.import")
                        enabled: editor.controller.hasSelection && !editor.controller.audioBusy && !editor.controller.generating
                        onTriggered: editor.importRequested()
                    }
                    MenuItem {
                        text: I18n.text("land.audio.silence")
                        enabled: editor.controller.hasSelection && !editor.controller.audioBusy && !editor.controller.generating
                        onTriggered: editor.controller.insertSilence()
                    }
                    MenuItem {
                        text: I18n.text("land.audio.copy")
                        enabled: editor.controller.hasSelection && !editor.controller.audioBusy && !editor.controller.generating
                                 && editor.controller.copySources.length > 0
                        onTriggered: editor.copyRequested()
                    }
                    MenuItem {
                        text: I18n.text("land.audio.undo")
                        enabled: editor.controller.canUndoAudio && !editor.controller.generating
                        onTriggered: { waveArea.hasSel = false; editor.controller.undoAudio() }
                    }
                }
            }
        }
        ScrollView {
            id: trackScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
            ColumnLayout {
                id: trackBody
                width: trackScroll.availableWidth
                spacing: 5
                Item {
                    id: waveArea
                    objectName: "landWaveArea"
                    Layout.fillWidth: true
                    Layout.preferredHeight: editor.waveformHeight
                    DeskSlotTransfer {
                        anchors.fill: parent
                        z: 1
                        controller: editor.controller
                        itemId: editor.controller.selectedItemId
                        enabled: editor.allowDeskTransfer && editor.controller.hasSelection && !editor.controller.selectionLocked
                        dragEnabled: false
                    }
                    activeFocusOnTab: editor.compactAirEditor
                    // Directory previews support seeking and range playback; editing still requires a bound track.
                    readonly property bool canSelectRange: editor.controller.canEditAudio
                        || (editor.controller.toolsWorkflow && editor.controller.audioDirectoryPreview
                            && editor.controller.audioReady && !editor.controller.audioBusy)
                    property real selLeft: 0
                    property real selRight: 0
                    property bool hasSel: false
                    property real anchor: -1
                    readonly property string selectedItem: editor.controller.selectedItemId
                    readonly property string sourcePeaks: editor.controller.peaksSha256
                    readonly property string sourceBase: editor.controller.audioBaseId
                    readonly property string projectPath: Shell.client.openedPath
                    onHasSelChanged: editor.controller.setAudioSelection(hasSel)
                    onSelectedItemChanged: { hasSel = false; anchor = -1 }
                    onSourcePeaksChanged: { hasSel = false; anchor = -1 }
                    onSourceBaseChanged: { hasSel = false; anchor = -1 }
                    onProjectPathChanged: { hasSel = false; anchor = -1 }
                    Component.onDestruction: editor.controller.setAudioSelection(false)
                    WaveformItem {
                        id: waveform
                        anchors.fill: parent
                        peaksPath: editor.controller.peaksPath
                        peaksSha256: editor.controller.peaksSha256
                        durationMs: editor.controller.audioDurationMs
                        waveColor: Shell.theme.accent
                        tickColor: Shell.theme.textSecondary
                        baselineColor: Shell.theme.border
                    }
                    Text {
                        anchors.fill: parent
                        visible: editor.inAirProductionStage && !waveform.hasData
                        text: waveform.dataError ? I18n.text("air.track.wave_unavailable")
                              : editor.controller.audioBusy || editor.controller.peaksPath ? I18n.text("air.track.loading")
                              : editor.controller.audioReady ? editor.controller.audioStateLabel
                              : Shell.patchDeskActive && editor.controller.audioDetail ? editor.controller.audioDetail
                              : Shell.patchDeskActive && editor.controller.audioDirectoryPreview ? I18n.text("air.track.loading")
                              : I18n.text("tools.workbench.drop_audio")
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        maximumLineCount: 3
                        elide: Text.ElideMiddle
                        horizontalAlignment: Text.AlignHCenter
                        verticalAlignment: Text.AlignVCenter
                        font.pixelSize: Shell.theme.fontCaption
                        color: Shell.theme.textSecondary
                    }
                    Rectangle {
                        anchors.fill: parent
                        color: "transparent"
                        visible: editor.compactAirEditor && waveArea.activeFocus
                        border.width: 1
                        border.color: Shell.theme.focusRing
                    }
                    Rectangle {
                        visible: waveArea.hasSel
                        x: waveArea.selLeft * waveArea.width
                        width: (waveArea.selRight - waveArea.selLeft) * waveArea.width
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        color: Shell.theme.accent
                        opacity: 0.18
                    }
                    Rectangle {
                        id: playhead
                        objectName: "trackPlayhead"
                        visible: waveform.hasData
                                 && editor.controller.player.currentItemId === waveArea.selectedItem
                        width: 2
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        x: Math.round(editor.controller.player.positionRatio * (parent.width - width))
                        color: Shell.theme.text
                        Rectangle {
                            width: 6
                            height: 4
                            radius: 1
                            anchors.horizontalCenter: parent.horizontalCenter
                            color: parent.color
                        }
                    }
                    MouseArea {
                        objectName: "landWaveformSeek"
                        anchors.fill: parent
                        enabled: waveArea.canSelectRange
                        preventStealing: true
                        cursorShape: Qt.CrossCursor
                        onPressed: function(mouse) {
                            if (editor.compactAirEditor) waveArea.forceActiveFocus(Qt.MouseFocusReason)
                            waveArea.hasSel = false
                            waveArea.anchor = Math.min(1, Math.max(0, mouse.x / waveArea.width))
                        }
                        function updateRange(x) {
                            if (waveArea.anchor < 0) return
                            if (!waveArea.hasSel && Math.abs(x - waveArea.anchor * width) < 3) return
                            const pos = Math.min(1, Math.max(0, x / waveArea.width))
                            waveArea.selLeft = Math.min(waveArea.anchor, pos)
                            waveArea.selRight = Math.max(waveArea.anchor, pos)
                            waveArea.hasSel = waveArea.selRight > waveArea.selLeft
                        }
                        onPositionChanged: function(mouse) { updateRange(mouse.x) }
                        onReleased: function(mouse) {
                            // The final move can be coalesced while the window is painting.
                            updateRange(mouse.x)
                            if (!waveArea.hasSel && waveArea.anchor >= 0)
                                editor.controller.seekAudio(Math.min(1, Math.max(0, mouse.x / waveArea.width)))
                            waveArea.anchor = -1
                        }
                        onCanceled: { waveArea.anchor = -1; waveArea.hasSel = false }
                    }
                }
                RowLayout {
                    id: cropRow
                    Layout.fillWidth: true
                    spacing: 6
                    Flow { id: cropActions; Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 6
                        RowAction { id: keepAction; objectName: "landEditKeep"; keyHint: editor.compactAirEditor ? "Enter" : ""; label: I18n.language !== "" ? I18n.text("land.audio.edit_keep") : ""; enabled: waveArea.hasSel && editor.controller.canEditAudio; onActivated: { editor.controller.editAudio("keep", waveArea.selLeft, waveArea.selRight); waveArea.hasSel = false } }
                        RowAction { id: removeAction; objectName: "landEditRemove"; keyHint: editor.compactAirEditor ? "Del" : ""; label: I18n.language !== "" ? I18n.text("land.audio.edit_remove") : ""; enabled: waveArea.hasSel && editor.controller.canEditAudio && (!editor.compactAirEditor || waveArea.selLeft > 0 || waveArea.selRight < 1); onActivated: { editor.controller.editAudio("remove", waveArea.selLeft, waveArea.selRight); waveArea.hasSel = false } }
                        RowAction {
                            objectName: "landEditTrimSilence"
                            label: I18n.language !== "" ? I18n.text("land.audio.trim_silence") : ""
                            enabled: editor.controller.canEditAudio
                            onActivated: editor.controller.editAudio("trim_silence", 0, 0)
                        }
                        RowAction { objectName: "landEditReselect"; visible: !editor.compactAirEditor && !editor.controller.toolsWorkflow; label: I18n.language !== "" ? I18n.text("land.audio.clear_selection") : ""; enabled: waveArea.hasSel; onActivated: waveArea.hasSel = false }
                        RowAction { id: undoAction; objectName: "landEditUndo"; keyHint: editor.compactAirEditor ? "Ctrl+Z" : ""; label: I18n.language !== "" ? I18n.text(editor.compactAirEditor ? "air.audio.edit_undo" : "land.audio.edit_undo") : ""; enabled: editor.controller.canUndoEdit && editor.controller.canEditAudio; onActivated: { waveArea.hasSel = false; editor.controller.editAudio("undo", 0, 0) } }
                        RowAction { objectName: "landEditRedo"; visible: !editor.compactAirEditor || editor.controller.toolsWorkflow || editor.controller.canRedoEdit; label: I18n.language !== "" ? I18n.text("land.audio.edit_redo") : ""; enabled: editor.controller.canRedoEdit && editor.controller.canEditAudio; onActivated: { waveArea.hasSel = false; editor.controller.editAudio("redo", 0, 0) } }
                        RowAction { objectName: "landEditRestore"; label: I18n.language !== "" ? I18n.text("land.audio.restore") : ""; enabled: editor.controller.canEditAudio;  onActivated: { waveArea.hasSel = false; editor.controller.editAudio("restore", 0, 0) } }
                    }
                    RowLayout {
                        parent: editor.separateStageGain ? gainRow : cropRow
                        visible: editor.showTrackGain && (editor.inAirProductionStage || editor.controller.hasGainTrack)
                        enabled: editor.controller.hasGainTrack && editor.controller.canEditAudio
                        opacity: editor.controller.hasGainTrack ? 1 : 0
                        Layout.preferredWidth: Math.min(226, Math.max(138, editor.width - 400))
                        spacing: 5
                        Text {
                            id: gainLabel
                            text: I18n.language !== "" ? I18n.text("production.track.volume") : ""
                            color: Shell.theme.text
                            font.pixelSize: 12
                        }
                        Slider {
                            id: trackGain
                            objectName: "trackGainSlider"
                            Layout.fillWidth: true
                            Layout.minimumWidth: 55
                            implicitHeight: 28
                            from: -12; to: 12; stepSize: 0.1
                            snapMode: Slider.SnapAlways
                            wheelEnabled: false
                            value: editor.controller.trackGainDb
                            Accessible.name: gainLabel.text
                            readonly property string owner: JSON.stringify([Shell.client.openedPath,
                                editor.controller.language, editor.controller.selectedItemId, editor.controller.audioBaseId])
                            property string dragOwner: ""
                            onPressedChanged: {
                                if (pressed) dragOwner = owner
                                else {
                                    if (dragOwner === owner) editor.controller.saveTrackGain()
                                    dragOwner = ""
                                }
                            }
                            onMoved: {
                                if (pressed && dragOwner !== owner) return
                                editor.controller.previewTrackGain(value)
                                if (!pressed) editor.controller.saveTrackGain()
                            }
                            background: Rectangle {
                                x: trackGain.leftPadding; y: trackGain.topPadding + (trackGain.availableHeight - height) / 2
                                width: trackGain.availableWidth; height: 4; radius: 2
                                color: Shell.theme.border
                                Rectangle { width: trackGain.visualPosition * parent.width; height: parent.height; radius: 2; color: Shell.theme.accent }
                            }
                            handle: Rectangle {
                                x: trackGain.leftPadding + trackGain.visualPosition * (trackGain.availableWidth - width)
                                y: trackGain.topPadding + (trackGain.availableHeight - height) / 2
                                implicitWidth: 14; implicitHeight: 14; radius: 7
                                color: trackGain.pressed ? Shell.theme.tint : Shell.theme.surface
                                border.width: 2; border.color: trackGain.activeFocus ? Shell.theme.focusRing : Shell.theme.accent
                            }
                        }
                        Text {
                            objectName: "trackGainValue"
                            Layout.minimumWidth: 53
                            text: (editor.controller.trackGainDb > 0 ? "+" : "") + editor.controller.trackGainDb.toFixed(1) + " dB"
                            horizontalAlignment: Text.AlignRight
                            color: Shell.theme.textSecondary
                            font.pixelSize: 12
                        }
                    }
                }
                RowLayout {
                    id: gainRow
                    visible: editor.separateStageGain && editor.showTrackGain
                    Layout.fillWidth: true
                    Item { Layout.fillWidth: true }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Text { text: editor.controller.audioStateLabel; color: editor.controller.audioReady ? Shell.theme.success : Shell.theme.textSecondary; font.pixelSize: 11 }
                    Text { text: editor.controller.audioSourceLabel; color: Shell.theme.textSecondary; font.pixelSize: 11 }
                    Text {
                        objectName: "trackNormalizationResult"
                        readonly property var result: editor.controller.normalization
                        readonly property bool targetUnmet: !!result && result.processing_mode !== "disabled"
                                && result.integrated_loudness_status === "target_unmet"
                        visible: !editor.controller.audioDirectoryPreview && !!editor.controller.audioBaseId && !!text
                        text: {
                            if (I18n.language === "" || !result) return ""
                            if (result.processing_mode === "preserved_short") return I18n.text("land.audio.level_unmatched")
                            const warning = targetUnmet ? qsTr("响度未达标") : ""
                            const origin = result.base_only || editor.controller.trackGainDb !== 0 ? qsTr("处理底稿") : ""
                            if (typeof result.integrated_lufs !== "number" || typeof result.true_peak_dbtp !== "number")
                                return warning && origin ? origin + warning : warning
                            return (warning ? warning + " · " : "") + origin + I18n.text(result.loudness_method === "estimated" ? "land.audio.level_estimated"
                                                                                    : "land.audio.level_measured",
                                {"loudness": result.integrated_lufs.toFixed(1), "peak": result.true_peak_dbtp.toFixed(1)})
                        }
                        color: targetUnmet ? Shell.theme.warning : Shell.theme.textSecondary
                        Layout.minimumWidth: 0
                        elide: Text.ElideRight
                        ToolTip.visible: truncated && measurementHover.hovered
                        ToolTip.text: text
                        HoverHandler { id: measurementHover }
                        font.pixelSize: 11
                    }
                    Item { Layout.fillWidth: true }
                    Text { visible: !editor.controller.toolsWorkflow; text: editor.controller.textStatus; color: Shell.theme.warning; font.pixelSize: 11 }
                }
                Flow { id: audioActions; visible: !editor.compactAirEditor; Layout.fillWidth: true; spacing: 6
                    RowAction {
                        parent: editor.compactAirEditor ? cropActions : audioActions
                        objectName: "landAudioPlay"
                        label: I18n.language !== "" ? I18n.text(editor.controller.player.playing ? "land.audio.pause" : "land.audio.play") : ""
                        enabled: editor.controller.audioReady
                        onActivated: {
                            if (waveArea.hasSel)
                                editor.controller.toggleAudioRange(waveArea.selLeft, waveArea.selRight)
                            else
                                editor.controller.toggleAudio()
                        }
                    }
                    RowAction { objectName: "landAudioGenerate"; label: I18n.language !== "" ? I18n.text(editor.controller.generating ? "land.audio.generating" : "land.audio.generate") : ""; visible: editor.showGeneration && !editor.controller.toolsWorkflow; enabled: visible && editor.controller.hasSelection && !editor.controller.audioBusy && !editor.controller.generating; onActivated: editor.controller.generateAudio() }
                    RowAction { objectName: "landAudioUndo"; visible: editor.controller.category === "land"; label: I18n.language !== "" ? I18n.text("land.audio.undo") : ""; enabled: editor.controller.canUndoAudio && !editor.controller.generating;  onActivated: { waveArea.hasSel = false; editor.controller.undoAudio() } }
                    RowAction { objectName: "landAudioImport"; label: I18n.language !== "" ? I18n.text("land.audio.import") : ""; enabled: editor.controller.hasSelection && !editor.controller.audioBusy && !editor.controller.generating;  onActivated: editor.importRequested() }
                    RowAction { objectName: "landAudioSilence"; visible: editor.controller.category === "land"; label: I18n.language !== "" ? I18n.text("land.audio.silence") : ""; enabled: editor.controller.hasSelection && !editor.controller.audioBusy && !editor.controller.generating;  onActivated: editor.controller.insertSilence() }
                    RowAction { objectName: "landAudioCopy"; visible: editor.controller.category === "land"; label: I18n.language !== "" ? I18n.text("land.audio.copy") : ""; enabled: editor.controller.hasSelection && !editor.controller.audioBusy && !editor.controller.generating && editor.controller.copySources.length > 0;  onActivated: editor.copyRequested() }
                }
                RowLayout {
                    Layout.fillWidth: true
                    visible: audioDetail.text !== ""
                    spacing: Shell.theme.spaceSm
                    Text {
                        id: audioDetail
                        readonly property string issue: editor.controller.audioErrorLabel || editor.controller.player.lastErrorDetail
                        Layout.fillWidth: !noteText.visible
                        Layout.maximumWidth: noteText.visible ? trackBody.width / 2 : Number.POSITIVE_INFINITY
                        Layout.alignment: Qt.AlignTop
                        text: issue || editor.controller.audioDetail || (editor.slotNote ? I18n.text("land.audio.current") : "")
                        textFormat: Text.PlainText
                        color: issue ? Shell.theme.failure : Shell.theme.textSecondary
                        font.pixelSize: 12
                        wrapMode: Text.WordWrap
                    }
                    TextEdit {
                        id: noteText
                        objectName: "landSlotNoteText"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Layout.preferredWidth: 0
                        Layout.alignment: Qt.AlignTop
                        visible: text !== ""
                        text: editor.slotNote
                        textFormat: TextEdit.PlainText
                        readOnly: true
                        selectByMouse: true
                        activeFocusOnTab: visible
                        wrapMode: TextEdit.Wrap
                        color: Shell.theme.textSecondary
                        selectionColor: Shell.theme.tint
                        selectedTextColor: Shell.theme.text
                        font.pixelSize: 11
                    }
                }
            }
        }
    }
}
