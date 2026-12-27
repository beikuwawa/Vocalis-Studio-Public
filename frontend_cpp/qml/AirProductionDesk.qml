import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQml.Models
import Vocalis 1.0

ColumnLayout {
    id: desk
    objectName: "landProductionTable"
    required property var controller
    required property var productionDialogs
    required property bool choosingLyrics
    spacing: Shell.theme.spaceSm

    // displayRows already reflects the user's search, status filter and page.
    // The navigation indices point into that model, including its non-slot header.
    property int previousIndex: -1
    property int nextIndex: -1
    property int ordinal: 0
    property int total: 0
    // items.get() is a snapshot. Keep the stage bound to the same live roles as the list.
    readonly property var selectedModel: list.currentItem && list.currentItem.model && list.currentItem.model.itemId === selectedId
                                         ? list.currentItem.model : null
    readonly property string selectedId: controller.selectedItemId
    property string revealedId: ""

    function selectDisplayRow(index) {
        if (index < 0 || index >= visibleRows.items.count) return
        const row = visibleRows.items.get(index).model
        if (row.rowKind === "slot") controller.selectRow(row.sourceRow)
    }

    function syncSelection(forceReveal) {
        if (!visible) return
        let first = -1, selected = -1, preceding = -1, following = -1
        let lastSlot = -1, number = 0, selectedNumber = 0
        for (let i = 0; i < visibleRows.items.count; ++i) {
            const row = visibleRows.items.get(i).model
            if (row.rowKind !== "slot") continue
            if (first < 0) first = i
            ++number
            if (row.itemId === controller.selectedItemId) {
                selected = i
                selectedNumber = number
                preceding = lastSlot
            } else if (selected >= 0 && following < 0) {
                following = i
            }
            lastSlot = i
        }
        previousIndex = preceding
        nextIndex = following
        ordinal = selectedNumber
        total = number
        if (list.currentIndex !== selected) list.currentIndex = selected
        if (selected >= 0 && (forceReveal || revealedId !== selectedId)) {
            revealedId = selectedId
            const item = list.currentItem
            if (!item || item.y < list.contentY || item.y + item.height > list.contentY + list.height)
                list.positionViewAtIndex(selected, ListView.Contain)
        } else if (selected < 0 && first >= 0 && !controller.selectionLocked && !controller.textSaveError
                   && !controller.hasUnsavedText) {
            selectDisplayRow(first)
        }
    }

    onSelectedIdChanged: Qt.callLater(syncSelection)
    onVisibleChanged: if (visible) Qt.callLater(syncSelection, true)
    Component.onCompleted: Qt.callLater(syncSelection)
    Connections {
        target: desk.controller
        function onSelectionGuardChanged() {
            if (list.currentIndex < 0 && !desk.controller.selectionLocked) Qt.callLater(desk.syncSelection)
        }
        function onAirRecoveryLocated(displayRow) {
            if (displayRow >= 0) Qt.callLater(desk.syncSelection, true)
        }
    }

    RowLayout {
        id: columns
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumHeight: 0
        spacing: Shell.theme.spaceMd
        AirProductionStage {
            id: stage
            // 左栏约 62%，右栏占剩余约 38%，两栏贴齐内容宽度
            Layout.preferredWidth: (columns.width - columns.spacing) * 0.62
            Layout.minimumWidth: 0
            Layout.fillHeight: true
            fillHeight: true
            controller: desk.controller
            dialogs: desk.productionDialogs
            choosingLyrics: desk.choosingLyrics
            slot: desk.selectedModel
            ordinal: desk.ordinal
            total: desk.total
            canPrevious: desk.previousIndex >= 0
            canNext: desk.nextIndex >= 0
            onPreviousRequested: desk.selectDisplayRow(desk.previousIndex)
            onNextRequested: desk.selectDisplayRow(desk.nextIndex)
        }
        // 右栏「槽位清单」卡：卡头放搜索 + 批量控件，chips 常驻，列表撑满并自身滚动，卡脚完成度/刷新
        Rectangle {
            id: listCard
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.fillHeight: true
            radius: Shell.theme.radiusMd
            color: Shell.theme.surface
            border.color: Shell.theme.border
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: Shell.theme.spaceSm
                spacing: 6
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        text: qsTr("槽位清单")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        font.weight: Font.DemiBold
                    }
                    Item { Layout.fillWidth: true }
                    AirProductionBatch { controller: desk.controller }
                    BatchGenerationControls { controller: desk.controller; enabled: !desk.controller.airGenerationRestriction }
                }
                FxTextField {
                    id: queryField
                    objectName: "landQueryField"
                    Connections {
                        target: desk.controller
                        function onAirQueryCleared() { queryField.clear() }
                    }
                    Layout.fillWidth: true
                    implicitHeight: 26
                    placeholderText: I18n.language !== "" ? I18n.text("land.search") : ""
                    enabled: !desk.controller.selectionLocked
                    onAccepted: desk.controller.setQuery(text)
                    onEditingFinished: desk.controller.setQuery(text)
                }
                AudioStatusFilterBar {
                    id: filter
                    Layout.fillWidth: true
                    controller: desk.controller
                    scopeId: desk.controller.projectLabel + "/" + desk.controller.language + "/" + desk.controller.selectedGroupId
                }
                ListView {
                id: list
                objectName: "landSlotList"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                currentIndex: -1
                keyNavigationEnabled: false
                boundsBehavior: Flickable.StopAtBounds
                highlightMoveDuration: 0
                ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                model: DelegateModel {
                    id: visibleRows
                    model: desk.controller.displayRows
                    items.onChanged: Qt.callLater(desk.syncSelection)
                    delegate: Item {
                        id: entry
                        required property var model
                        required property int index
                        readonly property bool isSlot: model.rowKind === "slot"
                        readonly property bool selected: isSlot && model.itemId === desk.controller.selectedItemId
                        objectName: isSlot ? "landSlotRow" : "airKillHeader"
                        width: list.width - (list.contentHeight > list.height ? 10 : 0)
                        height: Math.max(36, Shell.theme.controlHeight)
                        AirKillEffectsHeader {
                            anchors.fill: parent
                            visible: entry.model.rowKind === "kill_header"
                            controller: desk.controller
                        }
                        ItemDelegate {
                            id: button
                            anchors.fill: parent
                            visible: entry.isSlot
                            focusPolicy: Qt.StrongFocus
                            hoverEnabled: true
                            padding: Shell.theme.spaceSm
                            leftPadding: padding + 5
                            Accessible.name: nameLabel.text + " " + I18n.text("production.audio_status." + entry.model.audioStatus)
                            Accessible.selected: entry.selected
                            objectName: "airSelect_" + entry.model.itemId
                            onClicked: desk.controller.selectRow(entry.model.sourceRow)
                            Keys.onReturnPressed: clicked()
                            Keys.onEnterPressed: clicked()
                            background: Rectangle {
                                radius: Shell.theme.radiusSm
                                color: entry.selected ? Shell.theme.tint : button.hovered ? Shell.theme.surfaceAlt : "transparent"
                                border.color: button.visualFocus ? Shell.theme.focusRing : "transparent"
                                Rectangle {
                                    anchors.left: parent.left
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: 2; height: parent.height * 0.56; radius: 1
                                    color: Shell.theme.accent
                                    visible: entry.selected
                                }
                            }
                            contentItem: RowLayout {
                                spacing: Shell.theme.spaceSm
                                Text {
                                    id: nameLabel
                                    Layout.fillWidth: true
                                    text: entry.model.filename
                                    textFormat: Text.PlainText
                                    elide: Text.ElideMiddle
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontBody
                                    font.weight: entry.selected ? Font.DemiBold : Font.Normal
                                }
                                AudioStatusBadge { audioStatus: entry.model.audioStatus }
                            }
                            ToolTip.visible: hovered
                            ToolTip.delay: 700
                            ToolTip.text: entry.model.filename + "\n" + entry.model.description
                        }
                        DropArea {
                            anchors.fill: parent
                            enabled: entry.isSlot && !desk.controller.selectionLocked
                            keys: ["text/uri-list"]
                            onEntered: function(drag) {
                                if (drag.hasUrls && drag.urls.length === 1 && (drag.supportedActions & Qt.CopyAction)
                                        && desk.controller.acceptsAirDrop(drag.urls[0])) drag.accept(Qt.CopyAction)
                                else drag.accepted = false
                            }
                            onDropped: function(drop) {
                                if (drop.hasUrls && drop.urls.length === 1 && (drop.supportedActions & Qt.CopyAction)
                                        && desk.controller.dropAirRow(entry.model.itemId, drop.urls[0])) {
                                    drop.accept(Qt.CopyAction)
                                } else drop.accepted = false
                            }
                        }
                        DeskSlotTransfer {
                            anchors.fill: parent
                            enabled: entry.isSlot && !desk.controller.selectionLocked
                            controller: desk.controller
                            itemId: entry.model.itemId
                            dragEnabled: false
                        }
                    }
                }
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 24
                    visible: list.count === 0 && desk.controller.audioFilter === "all"
                    text: desk.controller.emptyLabel || I18n.text("land.empty.no_match")
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontBody
                    wrapMode: Text.WordWrap
                    horizontalAlignment: Text.AlignHCenter
                }
                AudioStatusEmptyState {
                    anchors.centerIn: parent
                    width: parent.width - 24
                    visible: filter.ready && desk.controller.audioFilter !== "all" && list.count === 0
                    controller: desk.controller
                }
                }
                // 卡脚：完成度 + 刷新（窄卡时让位给列表，完成度在页头 badge 仍可见）
                RowLayout {
                    Layout.fillWidth: true
                    Layout.preferredHeight: visible ? implicitHeight : 0
                    visible: listCard.width >= 420
                    spacing: 6
                    Text {
                        Layout.fillWidth: true
                        text: desk.controller.completionLabel
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: 11
                        elide: Text.ElideRight
                    }
                    FxButton {
                        objectName: "productionCompletionRefresh"
                        compact: true
                        enabled: desk.controller.completionCanRefresh
                        label: I18n.language !== "" ? I18n.text("settings.refresh") : ""
                        onActivated: desk.controller.refreshCompletedFiles()
                    }
                }
            }
        }
    }
    RowLayout {
        visible: desk.controller.canPrev || desk.controller.canNext
        Layout.fillWidth: true
        Text { Layout.fillWidth: true; text: desk.controller.pageLabel; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption }
        FxButton { objectName: "landPrevPage"; compact: true; label: I18n.text("land.page.prev"); enabled: desk.controller.canPrev && !desk.controller.selectionLocked; onActivated: desk.controller.prevPage() }
        FxButton { objectName: "landNextPage"; compact: true; label: I18n.text("land.page.next"); enabled: desk.controller.canNext && !desk.controller.selectionLocked; onActivated: desk.controller.nextPage() }
    }
}
