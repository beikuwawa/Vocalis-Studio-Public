import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0
Rectangle {
    id: view
    objectName: "landThreeColumnPreview"
    readonly property var theme: Shell.theme
    required property var controller
    property Component rowGenerationRail
    readonly property bool toolsMode: controller.toolsWorkflow
    readonly property bool showSpeakerSources: !toolsMode && Shell.client.openedSpeakers.length > 1
    property bool choosingLyrics: false
    property string receivedAudioSlot: ""
    Timer {
        id: audioDropReceipt
        interval: 1100
        onTriggered: view.receivedAudioSlot = ""
    }
    signal importRequested()
    signal chooseSlotAudio(string itemId)
    signal copyRequested()
    readonly property var categories: controller.threeColumnCategories
    readonly property string categoryId: controller.selectedGroupId
    readonly property string triggerId: controller.threeColumnTriggerId
    readonly property string slotId: controller.selectedItemId
    property string query: ""
    property string expandedItemId: ""
    property string requestedTrackId: ""
    property int requestedTrackIndex: -1
    readonly property var triggers: controller.threeColumnTriggers
    readonly property var trigger: triggers.find(item => item.id === triggerId)
    readonly property var slots: trigger ? trigger.slots : []
    readonly property var filteredTriggers: {
        const term = query.trim().toLowerCase()
        return term ? triggers.filter(item => item.title.toLowerCase().includes(term)
            || item.key.toLowerCase().includes(term)
            || item.slots.some(slot => slot.filename.toLowerCase().includes(term)
                || slot.description.toLowerCase().includes(term))) : triggers
    }
    color: theme.surface
    radius: theme.radiusMd
    border.width: 1
    border.color: theme.border
    clip: true

    onCategoryIdChanged: {
        queryBox.clear()
        Qt.callLater(view.revealTrigger)
    }
    onTriggerIdChanged: detailList.contentY = 0
    readonly property string noteSpeaker: toolsMode ? controller.noteSpeakerId
            : (Shell.infer.productionSpeakerId || Shell.training.currentSpeakerId)
    readonly property bool noteScopeReady: !!noteSpeaker && controller.loaded
            && (toolsMode || !Shell.infer.productionSpeakerPending) && controller.noteSpeakerId === noteSpeaker
    onSlotIdChanged: updateTrackOwner()
    function updateTrackOwner() {
        if (requestedTrackId && requestedTrackId === slotId) {
            detailList.currentIndex = requestedTrackIndex
            expandedItemId = requestedTrackId
            requestedTrackId = ""
        } else if (expandedItemId !== slotId) {
            expandedItemId = ""
        }
    }
    function toggleTrack(itemId, index) {
        if (expandedItemId === itemId && slotId === itemId) {
            if (!controller.selectionLocked) {
                controller.pauseAudio()
                expandedItemId = ""
                requestedTrackId = ""
            }
            return
        }
        requestedTrackId = itemId
        requestedTrackIndex = index
        controller.selectThreeColumnSlot(itemId)
        updateTrackOwner()
        if (requestedTrackId && !controller.hasUnsavedText && !controller.textWritePending)
            requestedTrackId = ""
    }
    function revealTrigger() {
        const index = filteredTriggers.findIndex(item => item.id === triggerId)
        if (index >= 0) triggerList.positionViewAtIndex(index, ListView.Center)
    }
    Item { id: parkedEditor; visible: false }
    CurrentTrackEditor {
        parent: detailList.currentItem && detailList.currentItem.itemId === view.slotId
                ? detailList.currentItem.editorHost : parkedEditor
        anchors.fill: parent
        controller: view.controller
        compactAirEditor: true
        showLandTools: true
        showGeneration: !view.toolsMode
        filenameMarker: view.showSpeakerSources ? trackSourceMarker : null
        showTrackGain: enabled
        allowDeskTransfer: true
        slotNote: view.noteScopeReady && enabled && detailList.currentItem
                  ? detailList.currentItem.slotNote : ""
        enabled: parent !== parkedEditor && view.expandedItemId === view.slotId
        onImportRequested: {
            if (view.toolsMode) view.chooseSlotAudio(view.slotId)
            else view.importRequested()
        }
        onCopyRequested: view.copyRequested()
    }
    component SourceDot: Rectangle {
        id: marker
        required property string speakerName
        required property color speakerColor
        readonly property bool hovered: sourceHover.hovered
        visible: view.showSpeakerSources && speakerName !== ""
        implicitWidth: 8; implicitHeight: 8
        radius: 4
        color: speakerColor
        Accessible.role: Accessible.StaticText
        Accessible.name: qsTr("台词来源：%1").arg(speakerName)
        HoverHandler { id: sourceHover }
        ToolTip.visible: visible && hovered && !detailList.moving
        ToolTip.delay: 400
        ToolTip.text: marker.Accessible.name
    }
    Component {
        id: trackSourceMarker
        SourceDot {
            readonly property var row: detailList.currentItem && detailList.currentItem.itemId === view.slotId
                                       ? detailList.currentItem : null
            speakerName: row ? row.sourceSpeakerName : ""
            speakerColor: row ? row.sourceSpeakerColor : "transparent"
        }
    }
    component Heading: Text {
        color: view.theme.text
        font.pixelSize: 15
        font.weight: Font.DemiBold
        textFormat: Text.PlainText
        elide: Text.ElideRight
    }
    component Caption: Text {
        color: view.theme.textSecondary
        font.pixelSize: 11
        textFormat: Text.PlainText
        elide: Text.ElideRight
    }
    component Pill: Rectangle {
        property alias text: caption.text
        // 计数超长最多占父宽 45%，左侧省略（长数字不破版）
        implicitWidth: Math.min(caption.implicitWidth + 14, view.width * 0.45)
        implicitHeight: 22
        radius: 5
        color: view.theme.tint
        Caption {
            id: caption
            width: Math.min(implicitWidth, parent.width - 14)
            anchors.centerIn: parent
            color: view.theme.accentText
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideLeft
        }
    }
    component Picker: ItemDelegate {
        id: choice
        property string title
        property string note
        property string badge
        property bool picked
        property string stateMark
        property color stateTone: view.theme.textSecondary
        implicitHeight: note ? 48 : 32
        padding: 8
        hoverEnabled: true
        Accessible.name: title
        Accessible.selected: picked
        background: Rectangle {
            radius: 6
            color: choice.picked ? view.theme.tint : choice.hovered ? view.theme.elevated : "transparent"
            border.width: choice.activeFocus ? 1 : 0
            border.color: view.theme.focusRing
            Rectangle {
                visible: choice.picked
                x: 0; y: 6; width: 3; height: parent.height - 12
                radius: 2; color: view.theme.accent
            }
        }
        contentItem: RowLayout {
            spacing: 6
            Item {
                visible: choice.stateMark !== ""
                Layout.preferredWidth: 10
                Layout.preferredHeight: 10
                Rectangle {
                    anchors.centerIn: parent
                    width: choice.stateMark === "ring" ? 10 : 6
                    height: width
                    radius: width / 2
                    color: choice.stateMark === "ring" ? "transparent" : choice.stateTone
                    border.width: choice.stateMark === "ring" ? 1 : 0
                    border.color: choice.stateTone
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Heading { Layout.fillWidth: true; text: choice.title; font.pixelSize: 12 }
                Caption { Layout.fillWidth: true; visible: choice.note !== ""; text: choice.note }
            }
            // 计数最多占 Picker 宽 45%，左侧省略（长数字不挤标题）
            Caption {
                id: pickerBadge
                text: choice.badge
                color: choice.picked ? view.theme.accentText : view.theme.textSecondary
                width: Math.min(implicitWidth, choice.width * 0.45)
                font.family: "Consolas"
                font.pixelSize: 10
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideLeft
            }
        }
    }

    RowLayout {
        anchors.fill: parent
        anchors.margins: 1
        spacing: 0

        Rectangle {
            Layout.fillHeight: true
            Layout.preferredWidth: Math.min(180, Math.max(117, view.width * 0.15))
            color: view.theme.surfaceAlt
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 10
                spacing: 7
                Heading { Layout.fillWidth: true; text: qsTr("分类") }
                ListView {
                    id: categoryList
                    objectName: "landPreviewCategories"
                    Layout.fillWidth: true; Layout.fillHeight: true
                    clip: true
                    model: view.categories
                    boundsBehavior: Flickable.StopAtBounds
                    ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                    delegate: Column {
                        id: categoryEntry
                        required property var modelData
                        required property int index
                        width: categoryList.width
                        Caption {
                            visible: categoryEntry.index === 0 ||
                                view.categories[categoryEntry.index - 1].section !== categoryEntry.modelData.section
                            height: visible ? 23 : 0
                            leftPadding: 7
                            verticalAlignment: Text.AlignVCenter
                            text: categoryEntry.modelData.section === "crew" ? qsTr("车组") : qsTr("无线电")
                        }
                        Picker {
                            objectName: "landCategory:" + categoryEntry.modelData.id
                            enabled: view.controller.landProductionGroups.includes(categoryEntry.modelData.section)
                            opacity: enabled ? 1 : 0.45
                            width: parent.width
                            title: categoryEntry.modelData.title
                            badge: String(categoryEntry.modelData.count)
                            picked: view.categoryId === categoryEntry.modelData.id
                            stateMark: "ring"
                            stateTone: view.controller.threeColumnCategoryAudioStates[categoryEntry.modelData.id] === "exported"
                                       ? view.theme.success : view.theme.textSecondary
                            onClicked: view.controller.selectThreeColumnCategory(categoryEntry.modelData.id)
                        }
                    }
                }
            }
        }

        Rectangle { Layout.preferredWidth: 1; Layout.fillHeight: true; color: view.theme.border }

        ColumnLayout {
            Layout.fillWidth: false
            Layout.fillHeight: true
            Layout.preferredWidth: Math.min(300, Math.max(178, view.width * 0.24))
            Layout.margins: 10
            spacing: 7
            RowLayout {
                Layout.fillWidth: true
                Heading { Layout.fillWidth: true; text: qsTr("触发组") }
                Caption { text: qsTr("%1 组").arg(view.filteredTriggers.length) }
            }
            FxTextField {
                id: queryBox
                objectName: "landPreviewQuery"
                Layout.fillWidth: true
                placeholderText: qsTr("搜索触发或文件名")
                onTextChanged: view.query = text
            }
            ListView {
                id: triggerList
                objectName: "landPreviewTriggers"
                Layout.fillWidth: true; Layout.fillHeight: true
                clip: true
                model: view.filteredTriggers
                spacing: 2
                boundsBehavior: Flickable.StopAtBounds
                Component.onCompleted: Qt.callLater(view.revealTrigger)
                ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                delegate: Picker {
                    required property var modelData
                    readonly property var stateCounts: view.controller.threeColumnTriggerAudioCounts[modelData.id]
                    objectName: "landTrigger:" + modelData.id
                    width: triggerList.width - 6
                    title: modelData.title
                    note: modelData.key
                    badge: String(modelData.slots.length)
                    picked: view.triggerId === modelData.id
                    stateMark: "dot"
                    stateTone: !stateCounts || stateCounts.all === stateCounts.not_generated ? view.theme.textSecondary
                              : stateCounts.all === stateCounts.exported ? view.theme.success : view.theme.warning
                    onClicked: view.controller.selectThreeColumnTrigger(modelData.id)
                    ToolTip.visible: hovered
                    ToolTip.delay: 700
                    ToolTip.text: stateCounts ? modelData.key + "\n" + I18n.text(view.toolsMode
                                                           ? "tools.audio_status.not_imported" : "production.audio_status.not_generated")
                                                           + " " + stateCounts.not_generated + "\n"
                                                           + I18n.text("production.audio_status.not_exported") + " "
                                                           + stateCounts.not_exported + "\n"
                                                           + I18n.text("production.audio_status.exported") + " "
                                                           + stateCounts.exported : modelData.key
                }
                Caption {
                    visible: triggerList.count === 0
                    anchors.centerIn: parent
                    text: qsTr("没有匹配的触发")
                }
            }
        }

        Rectangle { Layout.preferredWidth: 1; Layout.fillHeight: true; color: view.theme.border }

        ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            Layout.minimumWidth: 245
            Layout.margins: 12
            spacing: 7
            RowLayout {
                Layout.fillWidth: true
                Heading { Layout.fillWidth: true; text: view.trigger ? view.trigger.title : qsTr("选择触发组"); font.pixelSize: 18 }
                Pill { visible: !!view.trigger; text: qsTr("%1 个槽位").arg(view.slots.length) }
                FxButton {
                    objectName: "landThreeColumnAllocate"
                    compact: true
                    enabled: view.slots.length > 1 && !view.controller.busy && !view.controller.selectionLocked
                    label: qsTr("组内分配")
                    onActivated: view.controller.openAllocationForFamily(view.triggerId)
                }
            }
            Caption { Layout.fillWidth: true; text: view.trigger ? view.trigger.key : "" }
            AudioStatusFilterBar {
                id: landAudioFilter
                visible: !!view.trigger
                Layout.fillWidth: true
                controller: view.controller
                scopeId: view.controller.projectLabel + "/" + view.categoryId + "/" + view.triggerId
            }
            ListView {
                id: detailList
                objectName: "landPreviewSlots"
                Layout.fillWidth: true; Layout.fillHeight: true
                clip: true
                model: view.controller.threeColumnSlots
                function prefetchWaveRange() {
                    if (!view.visible || !count) return
                    const first = Math.max(0, indexAt(1, contentY + 1))
                    const last = indexAt(1, Math.min(contentHeight, contentY + height) - 1)
                    view.controller.prefetchAirRows(first, last >= first ? last : first + Math.ceil(height / 64))
                }
                onContentYChanged: Qt.callLater(prefetchWaveRange)
                onHeightChanged: Qt.callLater(prefetchWaveRange)
                onCountChanged: Qt.callLater(prefetchWaveRange)
                onContentHeightChanged: Qt.callLater(prefetchWaveRange)
                onCurrentItemChanged: Qt.callLater(prefetchWaveRange)
                Component.onCompleted: Qt.callLater(prefetchWaveRange)
                currentIndex: -1
                spacing: 5
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                delegate: Rectangle {
                    id: slot
                    required property int index
                    required property string itemId
                    required property string displayLabel
                    required property string filename
                    required property string description
                    required property string slotNote
                    required property string sourceSpeakerName
                    required property color sourceSpeakerColor
                    required property string lineText
                    required property string statusLabel
                    required property bool hasAudio
                    required property string audioStatus
                    required property bool hasPreviousFormal
                    readonly property bool selected: view.slotId === itemId
                    required property var rowWave
                    readonly property real headerHeight: 64
                    readonly property bool showingTrack: selected && view.expandedItemId === itemId
                    readonly property bool trackReady: selected ? view.controller.audioReady : rowWave.state === "ready"
                    readonly property string currentText: selected ? view.controller.textDraft : lineText
                    property alias editorHost: drawer.editorHost
                    objectName: "landSlot:" + itemId
                    width: detailList.width - 6
                    height: headerHeight + drawer.height
                    color: selected ? view.theme.tint : rowHover.hovered ? view.theme.elevated
                          : index % 2 ? view.theme.surfaceAlt : view.theme.surface
                    radius: 6
                    border.color: view.theme.border
                    Accessible.role: Accessible.ListItem
                    Accessible.name: filename
                    HoverHandler { id: rowHover }

                    Row {
                        width: parent.width
                        height: slot.headerHeight
                        readonly property real actionWidth: Math.min(width * 0.31, Math.max(116, width * 0.22))
                        readonly property real nameWidth: Math.floor((width - actionWidth) * 0.34)
                        readonly property real trackWidth: Math.floor((width - actionWidth) * 0.27)

                        Item {
                            width: parent.nameWidth
                            height: parent.height
                            Column {
                                x: 8
                                width: Math.max(0, parent.width - 14)
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 2
                                RowLayout {
                                    width: parent.width
                                    spacing: 5
                                    SourceDot {
                                        objectName: "landSlotSource:" + slot.itemId
                                        speakerName: slot.sourceSpeakerName
                                        speakerColor: slot.sourceSpeakerColor
                                    }
                                    Heading { Layout.fillWidth: true; text: slot.displayLabel; font.pixelSize: 12 }
                                }
                                RowLayout {
                                    width: parent.width
                                    spacing: 5
                                    ToolsTrackStatusDot {
                                        id: toolStatus
                                        visible: view.toolsMode
                                        audioStatus: slot.audioStatus
                                    }
                                    Caption { Layout.fillWidth: true; text: slot.filename; elide: Text.ElideMiddle }
                                }
                                RowLayout {
                                    visible: !view.toolsMode
                                    width: parent.width
                                    spacing: 5
                                    AudioStatusBadge { audioStatus: slot.audioStatus }
                                    Caption {
                                        visible: !!slot.sourceSpeakerName
                                        Layout.fillWidth: true
                                        text: qsTr("说话人：%1").arg(slot.sourceSpeakerName)
                                        elide: Text.ElideRight
                                        ToolTip.visible: truncated && speakerHover.hovered
                                        ToolTip.text: text
                                        HoverHandler { id: speakerHover }
                                    }
                                }
                            }
                            HoverHandler { id: nameHover }
                            TapHandler {
                                enabled: view.toolsMode
                                onTapped: view.controller.selectThreeColumnSlot(slot.itemId)
                            }
                            ToolTip.visible: view.toolsMode && nameHover.hovered
                            ToolTip.delay: 700
                            ToolTip.text: slot.filename + (view.toolsMode ? "\n" + toolStatus.statusLabel : "")
                                          + (slot.description ? "\n" + slot.description : "")
                        }
                        Item {
                            width: parent.width - parent.nameWidth - parent.trackWidth - parent.actionWidth
                            height: parent.height
                            TextArea {
                                id: rowText
                                objectName: "landThreeColumnText:" + slot.itemId
                                anchors.fill: parent
                                anchors.margins: 4
                                padding: 6
                                font.pixelSize: 12
                                color: view.theme.text
                                placeholderTextColor: view.theme.textSecondary
                                selectionColor: view.theme.tint
                                selectedTextColor: view.theme.text
                                placeholderText: I18n.text("land.text.empty")
                                wrapMode: TextArea.WordWrap
                                clip: true
                                readOnly: !slot.selected || !view.controller.canFocusTextRow
                                property bool syncing: false
                                function syncText() {
                                    if (text === slot.currentText) return
                                    syncing = true
                                    text = slot.currentText
                                    syncing = false
                                }
                                Component.onCompleted: syncText()
                                Connections {
                                    target: slot
                                    function onCurrentTextChanged() { rowText.syncText() }
                                }
                                onTextChanged: if (!syncing && activeFocus && !readOnly) view.controller.setTextDraft(text)
                                onActiveFocusChanged: {
                                    if (activeFocus) view.controller.selectThreeColumnSlot(slot.itemId)
                                    else if (slot.selected && (view.controller.canSaveText || view.controller.textWritePending)
                                             && !view.choosingLyrics
                                             && !view.controller.lyricsPickerVisible && !view.controller.lyricsSwitchConfirmVisible)
                                        view.controller.saveText()
                                }
                                Keys.onPressed: function(event) {
                                    if (slot.selected && event.matches(StandardKey.Save)) {
                                        view.controller.saveText()
                                        event.accepted = true
                                    }
                                }
                                background: Rectangle {
                                    color: view.theme.surfaceAlt
                                    border.color: rowText.activeFocus ? view.theme.focusRing : view.theme.border
                                    radius: 6
                                }
                            }
                        }
                        ItemDelegate {
                            id: miniTrack
                            objectName: "landThreeColumnTrack:" + slot.itemId
                            width: parent.trackWidth
                            height: parent.height
                            padding: 7
                            hoverEnabled: true
                            Accessible.name: slot.filename + " · " + I18n.text("land.audio.current")
                            readonly property bool directoryAudio: !!view.controller.directoryTrackRevisions[slot.itemId]
                            readonly property bool ownsJob: !view.toolsMode && view.controller.generationItemId === slot.itemId
                                && view.controller.generationLabel !== ""
                            readonly property bool taskFailed: ownsJob && view.controller.generationPhase === "failed"
                            readonly property bool showTask: ownsJob && (view.controller.generationRunning || taskFailed)
                            onClicked: {
                                if (view.toolsMode && slot.audioStatus === "not_generated" && !slot.hasAudio && !directoryAudio)
                                    view.chooseSlotAudio(slot.itemId)
                                else view.toggleTrack(slot.itemId, slot.index)
                            }
                            background: Rectangle {
                                x: 4; y: 4
                                width: miniTrack.width - 8; height: miniTrack.height - 8
                                radius: 5
                                color: rowDrop.containsDrag ? view.theme.tint : miniTrack.hovered ? view.theme.elevated : view.theme.surface
                                border.color: rowDrop.containsDrag ? view.theme.accent : miniTrack.taskFailed ? view.theme.danger
                                    : miniTrack.activeFocus ? view.theme.focusRing : view.theme.border
                            }
                            contentItem: Item {
                                WaveformItem {
                                    id: wave
                                    anchors.fill: parent
                                    visible: !miniTrack.showTask && view.receivedAudioSlot !== slot.itemId
                                             && peaksPath !== "" && hasData
                                    peaksPath: slot.selected && view.controller.peaksPath ? view.controller.peaksPath : slot.rowWave.path || ""
                                    peaksSha256: slot.selected && view.controller.peaksPath ? view.controller.peaksSha256 : slot.rowWave.sha256 || ""
                                    durationMs: slot.selected ? view.controller.audioDurationMs : slot.rowWave.duration_ms || 0
                                    waveColor: view.theme.accent
                                    tickColor: view.theme.textSecondary
                                    baselineColor: view.theme.border
                                }
                                Caption {
                                    anchors.fill: parent
                                    visible: !miniTrack.showTask && !wave.visible
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                    wrapMode: Text.WordWrap
                                    maximumLineCount: 2
                                    text: view.receivedAudioSlot === slot.itemId ? qsTr("已收到音频")
                                          : wave.dataError !== "" || slot.trackReady ? I18n.text("air.track.wave_unavailable")
                                          : slot.selected && view.controller.hasAudio ? view.controller.audioStateLabel
                                          : slot.hasAudio || miniTrack.directoryAudio
                                            ? (slot.rowWave.state === "error" ? I18n.text("land.audio.failed")
                                               : !slot.rowWave.state || slot.rowWave.state === "loading" ? I18n.text("air.track.loading") : slot.statusLabel)
                                            : I18n.text("tools.workbench.drop_audio")
                                }
                                RowLayout {
                                    anchors.fill: parent
                                    visible: miniTrack.showTask
                                    spacing: 5
                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true
                                        spacing: 4
                                        Caption {
                                            Layout.fillWidth: true
                                            Layout.fillHeight: true
                                            text: miniTrack.taskFailed ? view.controller.generationError : view.controller.generationStageLabel
                                            color: miniTrack.taskFailed ? view.theme.danger : view.theme.textSecondary
                                            horizontalAlignment: Text.AlignHCenter
                                            verticalAlignment: Text.AlignVCenter
                                            ToolTip.visible: stageHover.hovered
                                            ToolTip.text: miniTrack.taskFailed ? view.controller.generationError : view.controller.generationLabel
                                            HoverHandler { id: stageHover }
                                        }
                                        Loader {
                                            Layout.fillWidth: true
                                            Layout.preferredHeight: 3
                                            active: view.controller.generationRunning && miniTrack.showTask
                                            visible: active
                                            sourceComponent: view.rowGenerationRail
                                        }
                                    }
                                    FxButton {
                                        objectName: "landThreeColumnRetry:" + slot.itemId
                                        visible: miniTrack.taskFailed
                                        compact: true
                                        label: I18n.text("settings.retry")
                                        enabled: miniTrack.taskFailed && Shell.infer.productionGenerationAllowed
                                                 && !view.controller.generating && !view.controller.generationRunning
                                        onActivated: view.controller.retryGeneration(slot.itemId)
                                    }
                                }
                            }
                            DropArea {
                                id: rowDrop
                                objectName: "landThreeColumnDrop:" + slot.itemId
                                anchors.fill: parent
                                keys: ["text/uri-list"]
                                onEntered: function(drag) {
                                    if (!drag.hasUrls || drag.urls.length !== 1 || !(drag.supportedActions & Qt.CopyAction)
                                            || !view.controller.acceptsLandDrop(slot.itemId, drag.urls[0])) {
                                        drag.accepted = false
                                        return
                                    }
                                    drag.accept(Qt.CopyAction)
                                }
                                onDropped: function(drop) {
                                    if (drop.hasUrls && drop.urls.length === 1 && (drop.supportedActions & Qt.CopyAction)
                                            && view.controller.dropLandRow(slot.itemId, drop.urls[0])) {
                                        view.receivedAudioSlot = slot.itemId
                                        audioDropReceipt.restart()
                                        if (view.slotId === slot.itemId) {
                                            detailList.currentIndex = slot.index
                                            view.expandedItemId = slot.itemId
                                        }
                                        drop.accept(Qt.CopyAction)
                                    } else drop.accepted = false
                                }
                            }
                            DeskSlotTransfer {
                                id: rowDeskTransfer
                                anchors.fill: parent
                                // The delegate receives a short click; the native drag
                                // takes over only after the platform drag threshold.
                                dragSurface: miniTrack
                                dragEnabled: !view.toolsMode || slot.hasAudio
                                enabled: !view.controller.selectionLocked
                                         || (!slot.selected && view.controller.textWritePending && view.controller.canFocusTextRow)
                                controller: view.controller
                                itemId: slot.itemId
                            }
                        }
                        Row {
                            width: parent.actionWidth
                            anchors.verticalCenter: parent.verticalCenter
                            leftPadding: 4; rightPadding: 4
                            spacing: 4
                            readonly property real actionSize: (width - leftPadding - rightPadding - spacing) / 2
                            ProductionRowAction {
                                objectName: "landThreeColumnGenerate:" + slot.itemId
                                visible: !view.toolsMode
                                width: parent.actionSize
                                label: view.controller.generating && slot.itemId === view.controller.generatingItemId
                                       ? I18n.text("land.audio.generating")
                                       : I18n.text(slot.audioStatus === "not_exported" || slot.audioStatus === "exported"
                                           ? "land.audio.confirm_action" : "land.audio.generate")
                                enabled: !view.toolsMode && Shell.infer.productionGenerationAllowed && !view.controller.audioBusy && !view.controller.generating
                                         && (slot.selected || !view.controller.selectionLocked)
                                         && slot.currentText.trim() !== ""
                                onActivated: view.controller.generateThreeColumnSlot(slot.itemId)
                            }
                            ProductionRowAction {
                                objectName: "toolsLandChooseAudio:" + slot.itemId
                                visible: view.toolsMode
                                width: parent.actionSize
                                label: I18n.text("land.audio.import")
                                enabled: view.toolsMode && !view.controller.selectionLocked && !view.controller.audioBusy
                                onActivated: view.chooseSlotAudio(slot.itemId)
                            }
                            ProductionRowAction {
                                objectName: "landThreeColumnExport:" + slot.itemId
                                width: parent.actionSize
                                label: I18n.text(slot.audioStatus === "not_exported" && slot.hasPreviousFormal
                                    ? "production.audio_status.re_export" : "tools.clip.export_column")
                                enabled: view.controller.canFocusTextRow && !view.controller.textSaveError
                                         && !view.controller.exportBusy && !view.controller.exporting
                                         && slot.trackReady && !(slot.selected ? view.controller.audioDirectoryPreview : slot.rowWave.directory_preview)
                                onActivated: view.controller.exportThreeColumnSlot(slot.itemId)
                            }
                        }
                    }
                    ProductionTrackDrawer {
                        id: drawer
                        width: slot.width
                        viewport: detailList
                        rowTop: slot.y
                        headerHeight: slot.headerHeight
                        expanded: slot.showingTrack
                        statusMessage: slot.audioStatus === "not_exported" && slot.hasPreviousFormal
                            ? I18n.text("production.audio_status.previous_formal") : ""
                    }
                }
                AudioStatusEmptyState {
                    parent: detailList
                    anchors.centerIn: detailList
                    width: detailList.width - 24
                    visible: !!view.trigger && landAudioFilter.ready
                             && view.controller.audioFilter !== "all" && detailList.count === 0
                    controller: view.controller
                    z: 1
                }
            }
        }
    }
}
