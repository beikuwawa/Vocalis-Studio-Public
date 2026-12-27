import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

RowLayout {
    id: page
    required property var controller
    required property var productionDialogs
    readonly property bool showLandThreeColumn: controller.category === "land"
    property bool choosingLyrics: false
    property alias quickSync: quickSyncPopup
    spacing: 8

    FxButton {
        objectName: "landLyricsSaveButton"
        tier: "header"
        label: I18n.language !== "" ? I18n.text("workbench.lyrics.save_as") : ""
        enabled: page.controller.hasSession && !page.controller.lyricsBusy && !page.controller.textSaveError
        onActivated: page.productionDialogs.namePreset.open()
    }
    FxButton {
        id: moreLyricsButton
        objectName: "landLyricsOpenButton"
        tier: "header"
        label: I18n.language !== "" ? I18n.text("workbench.more") : ""
        focusOnClick: false
        Menu {
            id: tableMenu
            objectName: "lyricsSelectionMenu"
            y: moreLyricsButton.height + 7
            width: Math.max(204, implicitWidth)
            padding: 5
            background: Rectangle {
                color: Shell.theme.surface
                border.color: Shell.theme.borderStrong
                radius: 11
            }
            delegate: MenuItem {
                id: menuEntry
                implicitWidth: Math.max(194, contentItem.implicitWidth + 24)
                implicitHeight: 38
                contentItem: Text {
                    text: menuEntry.text
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontBody
                    verticalAlignment: Text.AlignVCenter
                }
                background: Rectangle {
                    radius: 6
                    color: menuEntry.highlighted ? Shell.theme.tint : "transparent"
                }
            }
            onClosed: page.choosingLyrics = false
            MenuItem {
                objectName: "toolsImportLyrics"
                visible: page.controller.toolsWorkflow || page.controller.category === "air"
                height: visible ? implicitHeight : 0
                text: qsTr("导入台词表…")
                onTriggered: page.productionDialogs.openLyrics.open()
            }
            MenuItem {
                objectName: "toolsExportLyrics"
                visible: page.controller.toolsWorkflow || page.controller.category === "air"
                height: visible ? implicitHeight : 0
                text: qsTr("导出台词表…")
                onTriggered: page.productionDialogs.saveLyrics.open()
            }
            Action {
                objectName: "lyricsOpenSavedAction"
                text: I18n.text("lyrics.selection.open")
                onTriggered: page.controller.beginLyricsPicker()
            }
            Action {
                objectName: "lyricsRestoreAction"
                text: I18n.text("lyrics.selection.restore")
                onTriggered: page.controller.beginRestoreLyrics()
            }
        }
        enabled: page.controller.hasSession && page.controller.canFocusTextRow && !page.controller.textWritePending
        onActivated: { page.choosingLyrics = true; tableMenu.open() }
    }
    FxButton {
        id: quickSyncButton
        objectName: "landQuickSyncButton"
        tier: "header"
        label: I18n.language !== "" ? I18n.text("land.quick_sync.title") : ""
        visible: page.showLandThreeColumn && page.controller.landProductionGroups.includes("crew")
        enabled: page.controller.hasSession && page.controller.landScopeConfirmed && !page.controller.selectionLocked
        onActivated: quickSyncPopup.open()
    }

    FxDialog {
        id: quickSyncPopup
        objectName: "landQuickSyncPopup"
        parent: Overlay.overlay
        title: I18n.language !== "" ? I18n.text("land.quick_sync.title") : ""
        description: I18n.language !== "" ? I18n.text("land.quick_sync.description") : ""
        implicitWidth: 650
        height: Math.min(parent.height - 38, 610)
        closePolicy: page.controller.trackSyncRunning ? Popup.NoAutoClose : Popup.CloseOnEscape | Popup.CloseOnPressOutside
        onAboutToShow: page.controller.resetTrackSyncFeedback()
        onClosed: if (page.visible && quickSyncButton.visible) quickSyncButton.forceActiveFocus(Qt.PopupFocusReason)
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

        ScrollView {
            id: syncScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            contentHeight: syncOptions.implicitHeight
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
            GridLayout {
                id: syncOptions
                width: Math.max(0, syncScroll.availableWidth - Shell.theme.spaceSm)
                columns: width < 490 ? 1 : 2
                columnSpacing: Shell.theme.spaceMd
                rowSpacing: Shell.theme.spaceMd
                Repeater {
                    model: [
                        {event: "artillery", source: "artillery"},
                        {event: "armor_breached", source: "driver"},
                        {event: "fire", source: "driver"},
                        {event: "fire_engine", source: "driver"},
                        {event: "fire_extinguished", source: "driver"},
                        {event: "fire_fighting_compartment", source: "driver"},
                        {event: "fire_munition_compartment", source: "driver"},
                        {event: "damaged", source: "driver"},
                        {event: "weve_been_hit", source: "driver"},
                        {event: "stunned", source: "pair"},
                        {event: "unconscious", source: "pair"}
                    ]
                    delegate: ColumnLayout {
                        id: syncOption
                        required property var modelData
                        Layout.fillWidth: true
                        Layout.alignment: Qt.AlignTop
                        Layout.columnSpan: syncOption.modelData.event === "artillery" ? syncOptions.columns : 1
                        Layout.preferredWidth: syncOptions.width * Layout.columnSpan / syncOptions.columns
                        spacing: Shell.theme.spaceXs
                        FxButton {
                            Layout.fillWidth: true
                            objectName: "landQuickSync_" + syncOption.modelData.event
                            label: I18n.language !== "" ? I18n.text("land.quick_sync.event." + syncOption.modelData.event) : ""
                            enabled: !page.controller.trackSyncRunning && !page.controller.selectionLocked
                            onActivated: {
                                if (syncOption.modelData.event === "artillery") page.controller.syncArtilleryCoordinates()
                                else page.controller.syncCrewTracks(syncOption.modelData.event)
                            }
                        }
                        Text {
                            Layout.fillWidth: true
                            Layout.leftMargin: Shell.theme.spaceSm
                            text: I18n.language !== "" ? I18n.text("land.quick_sync.source." + syncOption.modelData.source) : ""
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                            wrapMode: Text.Wrap
                        }
                    }
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            FxProgressBar {
                objectName: "landQuickSyncProgress"
                visible: page.controller.trackSyncRunning
                active: visible
                indeterminate: true
                Layout.preferredWidth: 65
            }
            Text {
                objectName: "landQuickSyncResult"
                Layout.fillWidth: true
                text: page.controller.trackSyncStatus
                color: page.controller.trackSyncFailed ? Shell.theme.failure : Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.Wrap
            }
        }
        actions: FxButton {
            objectName: "landQuickSyncClose"
            compact: true
            label: I18n.language !== "" ? I18n.text("lyrics.selection.close") : ""
            enabled: !page.controller.trackSyncRunning
            onActivated: quickSyncPopup.close()
        }
    }
}
