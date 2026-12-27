import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Effects
import Vocalis 1.0

Item {
    id: page
    readonly property bool land: Shell.client.openedCategory === "land"
    readonly property var controller: land ? Shell.land : Shell.air
    readonly property int settingsBarHeight: Shell.theme.controlHeightSm + 24
    readonly property int trackAreaGap: 15
    signal exportRequested(string scope)
    function tr(key) { return I18n.language ? I18n.text(key) : "" }

    function closePanels() {
        settingsDialog.close()
        dialogs.scope.close()
        tableActions.quickSync.close()
    }
    onVisibleChanged: if (!visible) closePanels()
    Connections {
        target: Shell.client
        function onProjectOpened() { page.closePanels() }
    }

    component SettingsSummary: RowLayout {
        Layout.fillWidth: true
        spacing: 6
        FxButton {
            objectName: "toolsProcessingSummary"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredHeight: page.settingsBarHeight
            elideLabel: true
            compact: true
            label: page.tr("tools.audio_settings.title") + "   ·   " + Shell.audioSettings.appliedToolsSummary
            onActivated: settingsDialog.open()
        }
        FxButton {
            objectName: "productionAudioDesk"
            Layout.minimumWidth: implicitWidth
            Layout.preferredHeight: page.settingsBarHeight
            compact: true
            label: qsTr("音频调度台")
            enabled: page.controller.hasSession
            onActivated: Shell.audioDesk.open()
        }
    }

    ProductionDialogs { id: dialogs; anchors.fill: parent; controller: page.controller }
    LyricsPresetPicker { anchors.fill: parent; controller: page.controller }
    ColumnLayout {
        id: workArea
        anchors.fill: parent
        anchors.leftMargin: 16
        anchors.rightMargin: 16
        anchors.topMargin: 9
        anchors.bottomMargin: 12
        spacing: 9
        layer.enabled: settingsDialog.visible
        layer.effect: MultiEffect { blurEnabled: true; blur: 0.48; blurMax: 12 }

        FailureBar {
            visible: !!text
            text: page.controller.textSaveError || page.controller.errorLabel
            actionLabel: page.controller.textSaveError ? I18n.text("settings.retry") : ""
            actionEnabled: page.controller.canSaveText
            onActionTriggered: page.controller.retryTextSave()
        }

        GridLayout {
            Layout.fillWidth: true
            columns: width >= 860 ? 2 : 1
            columnSpacing: Shell.theme.spaceSm
            rowSpacing: Shell.theme.spaceSm
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                FxButton {
                    objectName: "landProductionScope"
                    visible: page.land
                    label: page.controller.landProductionGroups.length === 2 ? qsTr("制作范围 · 车组、无线电")
                           : page.controller.landProductionGroups.includes("crew") ? qsTr("制作范围 · 车组") : qsTr("制作范围 · 无线电")
                    enabled: page.controller.loaded && !page.controller.selectionLocked
                    onActivated: dialogs.scope.open()
                }
                ProductionTableActions {
                    id: tableActions
                    controller: page.controller
                    productionDialogs: dialogs
                }
                Text {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: page.land && page.controller.landProductionGroups.includes("crew") && page.controller.trackSyncStatus
                          ? page.controller.trackSyncStatus : page.controller.lyricsStatus
                    color: Shell.theme.textSecondary
                    textFormat: Text.PlainText
                    font.pixelSize: Shell.theme.fontCaption
                    elide: Text.ElideRight
                    ToolTip.visible: feedbackHover.hovered && truncated
                    ToolTip.text: text
                    HoverHandler { id: feedbackHover }
                }
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                spacing: Shell.theme.spaceSm
                FxButton {
                    objectName: "toolsOpenProducts"
                    label: page.tr("workspace.tools.open_products")
                    enabled: Shell.audioSettings.loaded && Shell.audioSettings.exportRoot !== ""
                    onActivated: Shell.openWorkspaceExports()
                }
                FxButton {
                    objectName: "toolsProductionAudit"
                    label: qsTr("产物审计")
                    enabled: page.controller.loaded && !page.controller.selectionLocked && !page.controller.exporting
                    onActivated: Shell.setPage(9)
                }
                FxButton {
                    objectName: "toolsProductionBuild"
                    label: qsTr("校对与打包")
                    enabled: page.controller.loaded && !page.controller.selectionLocked && !page.controller.exporting
                    onActivated: Shell.setPage(11)
                }
            }
        }
        Loader {
            Layout.fillWidth: true
            Layout.fillHeight: true
            sourceComponent: page.land ? landWorkspace : airWorkspace
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 6
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Text {
                    Layout.fillWidth: true
                    objectName: "toolsExportStatus"
                    text: page.controller.exportStatus !== "" ? page.controller.exportStatus : page.controller.countsLabel
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 11
                    maximumLineCount: 2
                    wrapMode: Text.Wrap
                    elide: Text.ElideRight
                    ToolTip.visible: truncated && exportHover.hovered
                    ToolTip.text: text
                    HoverHandler { id: exportHover }
                }
            }
            FxButton {
                visible: page.controller.canManualRecovery
                compact: true
                label: page.tr("workbench.recovery.manual")
                onActivated: page.controller.openManualRecovery()
            }
            PrimaryButton {
                objectName: "toolsExportCurrent"
                label: page.tr("tools.workbench.export_current")
                enabled: page.controller.audioReady && !page.controller.exportBusy && !page.controller.exporting
                onActivated: page.exportRequested("current")
            }
            FxButton {
                id: scopeButton
                compact: true
                label: ""
                indicator: "▾"
                Accessible.name: page.tr("tools.workbench.export_scope")
                enabled: page.controller.hasSession && !page.controller.exportBusy && !page.controller.exporting
                onActivated: scopeMenu.open()
                Menu {
                    id: scopeMenu
                    y: scopeButton.height
                    MenuItem { visible: page.land && page.controller.selectedGroupId !== ""; height: visible ? implicitHeight : 0; text: page.tr("tools.workbench.export_group"); onTriggered: page.exportRequested("group") }
                    MenuItem { text: page.tr("tools.workbench.export_all"); onTriggered: page.exportRequested("all") }
                }
            }
        }
    }

    Component {
        id: landWorkspace
        ColumnLayout {
            spacing: page.trackAreaGap
            SettingsSummary {}
            LandThreeColumnPreview {
                Layout.fillWidth: true
                Layout.fillHeight: true
                controller: Shell.land
                choosingLyrics: tableActions.choosingLyrics
                Component.onCompleted: controller.setLandThreeColumnActive(true)
                onChooseSlotAudio: function(itemId) { dialogs.openSlotAudio(itemId) }
                onImportRequested: dialogs.openSelectedSlotAudio()
                onCopyRequested: dialogs.copyAudio.open()
            }
        }
    }

    Component {
        id: airWorkspace
        SplitView {
            orientation: Qt.Horizontal
            handle: Rectangle { implicitWidth: 6; color: Shell.theme.border }
            ColumnLayout {
                objectName: "toolsTriggerNavigation"
                SplitView.preferredWidth: 252
                SplitView.minimumWidth: 170
                spacing: 7
                FxComboBox {
                    objectName: "toolsProductionLanguage"
                    Layout.fillWidth: true
                    readonly property var codes: ["zh", "jp", "en", "ru"]
                    model: codes.map(code => page.tr("air.language." + code))
                    currentIndex: codes.indexOf(page.controller.language)
                    label: currentIndex < 0 ? page.controller.language : model[currentIndex]
                    accessibleName: page.tr("project.workspace.language")
                    enabled: !page.controller.selectionLocked && !page.controller.busy
                    onActivated: function(index) { page.controller.setLanguage(codes[index]) }
                }
                FxTextField {
                    id: triggerQuery
                    objectName: "toolsTriggerQuery"
                    Connections {
                        target: page.controller
                        function onAirQueryCleared() { triggerQuery.clear() }
                    }
                    Layout.fillWidth: true
                    placeholderText: page.tr("tools.workbench.search")
                    enabled: !page.controller.selectionLocked
                    onAccepted: page.controller.setQuery(text)
                    onEditingFinished: page.controller.setQuery(text)
                }
                AudioStatusFilterBar {
                    Layout.fillWidth: true
                    controller: page.controller
                    scopeId: page.controller.projectLabel + "/" + page.controller.language
                }
                ListView {
                    id: triggerList
                    objectName: "toolsTriggerList"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    model: page.controller.displayRows
                    clip: true
                    spacing: 2
                    boundsBehavior: Flickable.StopAtBounds
                    ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                    delegate: ItemDelegate {
                        id: trigger
                        required property int sourceRow
                        required property string rowKind
                        required property string groupId
                        required property string itemId
                        required property bool hasAudio
                        required property string filename
                        required property string description
                        required property string audioStatus
                        objectName: "toolsSlotRow"
                        width: triggerList.width - 10
                        height: 49
                        leftPadding: 8
                        rightPadding: 8
                        hoverEnabled: true
                        highlighted: rowKind === "slot" && sourceRow === page.controller.selectedRow
                        Accessible.name: filename
                        Accessible.description: statusDot.statusLabel
                        onClicked: if (rowKind === "slot") page.controller.selectRow(sourceRow)
                        DeskSlotTransfer {
                            anchors.fill: parent
                            dragSurface: handle
                            controller: page.controller
                            itemId: trigger.itemId
                            enabled: trigger.rowKind === "slot" && !page.controller.selectionLocked
                            dragEnabled: trigger.hasAudio
                        }
                        background: Rectangle {
                            radius: 5
                            color: trigger.highlighted ? Shell.theme.tint
                                   : trigger.hovered ? Shell.theme.surfaceAlt : Shell.theme.surface
                            border.width: trigger.activeFocus ? 1 : 0
                            border.color: Shell.theme.focusRing
                        }
                        contentItem: ColumnLayout {
                            spacing: 2
                            RowLayout {
                                Layout.fillWidth: true
                                visible: trigger.rowKind === "slot"
                                spacing: 6
                                ToolsTrackStatusDot { id: statusDot; audioStatus: trigger.audioStatus }
                                Text {
                                    id: handle
                                    visible: trigger.hasAudio
                                    text: "⠿"
                                    color: Shell.theme.textSecondary
                                    HoverHandler { cursorShape: Qt.OpenHandCursor }
                                }
                                Text { Layout.fillWidth: true; text: trigger.filename; textFormat: Text.PlainText; color: Shell.theme.text; font.pixelSize: 12; elide: Text.ElideRight }
                                FxButton { objectName: trigger.groupId === "air_kill_effects" ? "airKillRemove" : ""; visible: trigger.groupId === "air_kill_effects"; compact: true; label: "移除"; enabled: !page.controller.selectionLocked; onActivated: dialogs.removeKillEffect(trigger.itemId) }
                            }
                            Text { visible: trigger.rowKind === "slot"; Layout.fillWidth: true; Layout.leftMargin: 14; text: trigger.description; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: 10; elide: Text.ElideRight }
                            AirKillEffectsHeader { visible: trigger.rowKind === "kill_header"; Layout.fillWidth: true; Layout.fillHeight: true; controller: page.controller }
                        }
                        ToolTip.visible: hovered
                        ToolTip.delay: 600
                        ToolTip.text: [filename, description, statusDot.statusLabel].filter(Boolean).join("\n")
                    }
                    Text {
                        anchors.centerIn: parent
                        visible: !triggerList.count
                        text: page.controller.emptyLabel
                        color: Shell.theme.textSecondary
                    }
                }
                RowLayout {
                    visible: page.controller.canPrev || page.controller.canNext
                    Layout.fillWidth: true
                    Text { Layout.fillWidth: true; text: page.controller.pageLabel; color: Shell.theme.textSecondary; font.pixelSize: 11; elide: Text.ElideRight }
                    FxButton { compact: true; label: "‹"; enabled: page.controller.canPrev && !page.controller.selectionLocked; onActivated: page.controller.prevPage(); Accessible.name: page.tr("land.page.prev") }
                    FxButton { compact: true; label: "›"; enabled: page.controller.canNext && !page.controller.selectionLocked; onActivated: page.controller.nextPage(); Accessible.name: page.tr("land.page.next") }
                }
            }
            ColumnLayout {
                SplitView.fillWidth: true
                SplitView.minimumWidth: 300
                spacing: page.trackAreaGap
                SettingsSummary {}
                CurrentTrackEditor {
                    id: currentTrack
                    objectName: "toolsCurrentTrack"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    controller: page.controller
                    collapsible: false
                    showGeneration: false
                    showTrackGain: true
                    allowDeskTransfer: true
                    waveformHeight: Math.max(88, Math.min(420, height - 220))
                    onImportRequested: dialogs.openSelectedSlotAudio()
                    onCopyRequested: dialogs.copyAudio.open()
                    DropArea {
                        anchors.fill: parent
                        enabled: page.controller.hasSelection && !page.controller.audioBusy && !page.controller.generating
                        keys: ["text/uri-list"]
                        onDropped: function(drop) {
                            if (!drop.hasUrls || drop.urls.length !== 1) { drop.accepted = false; return }
                            if (page.controller.dropAirRow(page.controller.selectedItemId, drop.urls[0]))
                                drop.acceptProposedAction()
                        }
                    }
                    Column {
                        anchors.horizontalCenter: parent.horizontalCenter
                        anchors.top: parent.top
                        anchors.topMargin: 56
                        width: parent.width - 32
                        spacing: 8
                        visible: !page.controller.audioReady
                        Text {
                            width: parent.width
                            text: page.controller.hasSelection ? page.controller.audioStateLabel : page.tr("tools.workbench.select_slot")
                            color: Shell.theme.textSecondary
                            textFormat: Text.PlainText
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.Wrap
                            font.pixelSize: 13
                        }
                        Text {
                            width: parent.width
                            visible: page.controller.hasSelection && !page.controller.hasAudio && !page.controller.audioBusy
                            text: page.tr("tools.workbench.drop_audio")
                            color: Shell.theme.textSecondary
                            textFormat: Text.PlainText
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.Wrap
                            font.pixelSize: 12
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    visible: page.controller.hasSelection && !page.controller.selectedKillEffect
                    ProductionLineEdit {
                        objectName: "toolsAirText"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 66
                        controller: page.controller
                        draftKey: page.controller.selectedItemId
                        choosingLyrics: tableActions.choosingLyrics
                        placeholderText: qsTr("当前条目台词")
                    }
                    FxButton {
                        objectName: "toolsAirSaveText"
                        label: page.controller.hasUnsavedText ? qsTr("保存台词 · 未保存") : qsTr("保存台词")
                        enabled: page.controller.canSaveText || !!page.controller.textSaveError
                        onActivated: page.controller.textSaveError ? page.controller.retryTextSave() : page.controller.saveText()
                    }
                }
            }
        }
    }

    Popup {
        id: settingsDialog
        objectName: "toolsProcessingDialog"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(640, parent.width - 32)
        height: Math.min(parent.height - 48, dialogContents.implicitHeight + 2 * padding)
        padding: Shell.theme.spaceLg
        modal: true
        dim: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        Overlay.modal: Rectangle { color: "#30382c23" }
        enter: Transition {
            ParallelAnimation {
                NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Shell.theme.animationsEnabled ? Shell.theme.durationBase : 0 }
                NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: Shell.theme.animationsEnabled ? Shell.theme.durationBase : 0; easing.type: Easing.OutCubic }
            }
        }
        exit: Transition {
            NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Shell.theme.animationsEnabled ? Shell.theme.durationExitFast : 0 }
        }
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            id: dialogContents
            spacing: Shell.theme.spaceMd
            RowLayout {
                Layout.fillWidth: true
                Text { Layout.fillWidth: true; text: page.tr("tools.audio_settings.title"); color: Shell.theme.text; font.pixelSize: Shell.theme.fontSubtitle; font.weight: Font.DemiBold }
                FxButton { compact: true; label: page.tr("lyrics.selection.close"); onActivated: settingsDialog.close() }
            }
            ScrollView {
                id: settingsScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredHeight: settingsPanel.implicitHeight
                clip: true
                contentWidth: availableWidth
                contentHeight: settingsPanel.implicitHeight
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                ProjectAudioSettingsPanel {
                    id: settingsPanel
                    width: settingsScroll.availableWidth - 10
                    controller: Shell.audioSettings
                    toolsDialog: true
                    combinedExport: true
                    processingOpen: true
                }
            }
        }
    }
}
