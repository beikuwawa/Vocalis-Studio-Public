// Main workspace tabs; the shell keeps all existing page instances alive.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: tabs
    objectName: "workspaceTabs"
    implicitHeight: 44
    color: Shell.theme.bg
    readonly property bool toolsWorkflow: Shell.client.openedWorkflow === "tools"
    property Item indicatedTab: null

    function updateIndicator() {
        indicatedTab = tabItems.itemAt(Shell.workspaceTab)
    }

    Connections {
        target: Shell
        function onPageChanged() { tabs.updateIndicator() }
    }

    RowLayout {
        id: tabRow
        anchors.fill: parent
        anchors.leftMargin: tabs.toolsWorkflow ? 16 : 0
        anchors.rightMargin: tabs.toolsWorkflow ? 16 : 0
        spacing: 0
        Repeater {
            id: tabItems
            model: Shell.workspaceTabLabels
            onItemAdded: tabs.updateIndicator()
            onItemRemoved: tabs.updateIndicator()
            delegate: Item {
                id: entry
                required property int index
                required property string modelData
                Layout.preferredWidth: title.implicitWidth + 38
                Layout.fillHeight: true
                readonly property bool selected: Shell.workspaceTab === index
                enabled: !Shell.workspaceSwitching
                activeFocusOnTab: true
                Accessible.role: Accessible.PageTab
                Accessible.name: modelData
                Accessible.selected: selected
                Rectangle {
                    anchors.fill: parent
                    color: entry.selected ? Shell.theme.surface
                         : tabMouse.containsMouse ? Shell.theme.surfaceAlt : "transparent"
                    border.width: entry.activeFocus ? 1 : 0
                    border.color: Shell.theme.focusRing
                }
                Text {
                    id: title
                    anchors.centerIn: parent
                    text: entry.modelData
                    textFormat: Text.PlainText
                    color: entry.selected ? Shell.theme.accentText : Shell.theme.textSecondary
                    font.pixelSize: 14
                    font.weight: entry.selected ? Font.DemiBold : Font.Normal
                    opacity: entry.enabled ? 1 : .65
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 2
                    visible: tabs.toolsWorkflow && entry.selected
                    color: Shell.theme.accent
                }
                Keys.onPressed: function(event) {
                    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                        Shell.selectWorkspaceTab(entry.index)
                        event.accepted = true
                    }
                }
                MouseArea {
                    id: tabMouse
                    anchors.fill: parent
                    enabled: entry.enabled
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: { entry.forceActiveFocus(); Shell.selectWorkspaceTab(entry.index) }
                }
            }
        }
        Item { Layout.fillWidth: true }
    }
    Rectangle {
        objectName: "workspaceTabIndicator"
        visible: !tabs.toolsWorkflow && tabs.indicatedTab !== null
        x: tabs.indicatedTab ? tabRow.x + tabs.indicatedTab.x : tabRow.x
        y: tabs.height - height
        width: tabs.indicatedTab ? tabs.indicatedTab.width : 0
        height: 2
        color: Shell.theme.accent
        Behavior on x {
            enabled: Shell.theme.animationsEnabled && !tabs.toolsWorkflow
            NumberAnimation { duration: 190; easing.type: Easing.OutCubic }
        }
        Behavior on width {
            enabled: Shell.theme.animationsEnabled && !tabs.toolsWorkflow
            NumberAnimation { duration: 190; easing.type: Easing.OutCubic }
        }
    }
    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 1
        color: Shell.theme.border
        z: -1
    }
}
