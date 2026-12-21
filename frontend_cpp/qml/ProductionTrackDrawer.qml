import QtQuick
import Vocalis 1.0

Item {
    id: drawer
    objectName: "inlineTrackDrawer"
    required property ListView viewport
    required property real rowTop
    required property real headerHeight
    required property bool expanded
    property string statusMessage: ""
    property alias editorHost: editorFrame
    readonly property real editorHeight: Math.max(155, Math.min(215, viewport.height - headerHeight))
    readonly property real openHeight: editorHeight + (statusMessage !== "" ? statusNote.implicitHeight + 6 : 0)
    y: headerHeight
    height: expanded ? openHeight : 0
    clip: true
    visible: height > 0
    Behavior on height {
        NumberAnimation {
            duration: Shell.theme.animationsEnabled ? Math.min(150, Shell.theme.durationBase) : 0
            easing.type: Easing.OutCubic
        }
    }
    onHeightChanged: {
        if (!expanded || viewport.moving || viewport.height <= 0) return
        // Reveal only the newly opened pixels if the row is at the bottom.
        const top = rowTop
        if (top < viewport.contentY || top >= viewport.contentY + viewport.height) return
        const needed = Math.min(top, top + headerHeight + height - viewport.height)
        if (needed > viewport.contentY) viewport.contentY = needed
    }
    Rectangle { anchors.fill: parent; color: Shell.theme.surface }
    Text {
        id: statusNote
        x: Shell.theme.spaceMd
        width: Math.max(0, parent.width - 2 * x)
        visible: drawer.statusMessage !== ""
        text: drawer.statusMessage
        textFormat: Text.PlainText
        color: Shell.theme.warning
        font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.WordWrap
    }
    Item {
        id: editorFrame
        x: Shell.theme.spaceMd
        y: drawer.statusMessage !== "" ? statusNote.implicitHeight + 6 : 0
        width: Math.max(0, parent.width - 2 * x)
        height: drawer.editorHeight
    }
}
