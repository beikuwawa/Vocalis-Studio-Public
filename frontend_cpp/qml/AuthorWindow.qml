// One independent author window; existing controller owns every edit/save/check.
import QtQuick
import QtQuick.Window
import QtQuick.Controls.Basic
import Vocalis 1.0

Window {
    id: authorWindow
    objectName: "authorWindow"
    property var hostWindow
    transientParent: hostWindow
    // 稿子是应用内单页两栏
    width: 1200
    height: 790
    minimumWidth: 860
    minimumHeight: 600
    flags: Qt.Window
    modality: Qt.NonModal
    visible: false
    color: Shell.theme.bg
    title: I18n.language !== "" ? I18n.text("author.title") : ""

    onClosing: function(close) {
        close.accepted = false
        Shell.author.requestClose()
    }
    onVisibleChanged: {
        if (!visible) {
            Shell.author.end()
            Shell.author.windowHost.release()
        }
    }

    AuthorEditor { anchors.fill: parent }
    Shortcut {
        sequence: "Escape"
        enabled: authorWindow.visible
        onActivated: Shell.author.requestClose()
    }
    Connections {
        target: Shell.author
        function onOpenRequested() {
            if (authorWindow.visible || Shell.showPreviewNotice()) return
            Shell.author.windowHost.present(authorWindow.hostWindow)
            authorWindow.x = authorWindow.hostWindow.x + (authorWindow.hostWindow.width - authorWindow.width) / 2
            authorWindow.y = authorWindow.hostWindow.y + (authorWindow.hostWindow.height - authorWindow.height) / 2
            authorWindow.visible = true
            Shell.author.begin()
        }
        function onCloseRequested() { authorWindow.visible = false }
    }
}
