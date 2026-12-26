import QtQuick
import Vocalis 1.0

Item {
    id: transfer
    required property var controller
    required property string itemId
    property Item dragSurface: transfer
    property bool dragEnabled: true
    DragHandler {
        parent: transfer.dragSurface
        enabled: transfer.enabled && transfer.dragEnabled
        target: null
        acceptedButtons: Qt.LeftButton
        grabPermissions: PointerHandler.CanTakeOverFromAnything
        onActiveChanged: if (active) {
            const track = transfer.controller.deskSlot(transfer.itemId, true)
            if (track.base_id || track.directory_revision) Shell.audioDesk.beginDrag(transfer, "track", track)
        }
    }
    Rectangle {
        anchors.fill: parent
        radius: 5
        visible: targetDrop.containsDrag
        color: Shell.theme.tint
        border.color: Shell.theme.accent
    }
    DropArea {
        id: targetDrop
        anchors.fill: parent
        keys: ["application/x-vocalis-desk-material"]
        onDropped: function(drop) {
            const target = transfer.controller.deskSlot(transfer.itemId, false)
            if (target.item_id && Shell.audioDesk.submitDrop(
                        drop.getDataAsString("application/x-vocalis-desk-material"), target))
                drop.accept(Qt.CopyAction)
            else drop.accepted = false
        }
    }
}
