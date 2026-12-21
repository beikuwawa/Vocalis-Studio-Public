// 主区工作区共用头条：项目导航不创建或替换项目会话。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import QtQml.Models
import Vocalis 1.0

Rectangle {
    id: header
    objectName: "workspaceHeader"
    property string workflow: Shell.workspaceWorkflow
    readonly property bool toolsWorkflow: workflow === "tools"
    property bool recentButtonVisible: true
    property bool overviewButtonVisible: Shell.client.openedPath !== ""
    property bool landingPresentation: false
    signal projectListRequested()
    readonly property bool returnToWorkbench: toolsWorkflow && (Shell.page === 5 || Shell.workspaceView === "overview")
    // 设计说明
    implicitHeight: toolsWorkflow ? 48 : landingPresentation ? 96 : 68
    color: landingPresentation ? "transparent" : toolsWorkflow ? Shell.theme.bg : Shell.theme.surface

    // 本页复用主区工作区按钮的尺寸和层级，不套用透视/玻璃卡片。
    component ActionButton: Rectangle {
        id: button
        property string label
        property bool primary: false
        property bool compact: false
        property bool dossierPrimary: false
        signal activated()
        implicitWidth: buttonLabel.implicitWidth + (compact ? 24 : primary ? 40 : 28)
        implicitHeight: compact ? 32 : primary ? 44 : 38
        radius: compact ? 8 : primary ? 10 : 9
        color: !enabled ? Shell.theme.surfaceAlt
              : button.dossierPrimary ? (buttonMouse.containsMouse ? Shell.theme.text : Shell.theme.accentText)
              : primary ? (buttonMouse.containsPress ? Shell.theme.accentPressed
                            : buttonMouse.containsMouse ? Shell.theme.accentHover : Shell.theme.accent)
                        : buttonMouse.containsPress ? Shell.theme.tint : Shell.theme.surface
        border.width: activeFocus ? 2 : 1
        border.color: activeFocus ? Shell.theme.focusRing
                      : primary ? (button.dossierPrimary ? Shell.theme.accentText : Shell.theme.accent)
                      : buttonMouse.containsMouse ? Shell.theme.accent : Shell.theme.borderStrong
        opacity: enabled ? 1 : 0.45
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: label
        Text {
            id: buttonLabel
            anchors.centerIn: parent
            text: button.label
            textFormat: Text.PlainText
            color: button.dossierPrimary && button.enabled ? Shell.theme.surface
                  : button.primary ? Shell.theme.onAccent : Shell.theme.text
            font.pixelSize: button.primary ? 14 : 13
            font.weight: button.primary ? Font.DemiBold : Font.Normal
        }
        Keys.onPressed: function(event) {
            if (button.enabled && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                                   || event.key === Qt.Key_Space)) {
                button.activated()
                event.accepted = true
            }
        }
        MouseArea {
            id: buttonMouse
            anchors.fill: parent
            hoverEnabled: true
            enabled: button.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: { button.forceActiveFocus(); button.activated() }
        }
    }

    FileDialog {
        id: openProjectDialog
        title: I18n.language !== "" ? I18n.text(header.toolsWorkflow
               ? "project.workspace.open_tools_descriptor" : "project.workspace.open_descriptor") : ""
        fileMode: FileDialog.OpenFile
        nameFilters: [I18n.language !== "" ? I18n.text("project.workspace.descriptor_filter") : ""]
        onAccepted: Shell.openWorkspaceFolder(selectedFile)
    }
    Rectangle {
        anchors.bottom: parent.bottom
        width: parent.width
        height: 1
        color: Shell.theme.border
        visible: !header.toolsWorkflow
    }
    // 单行区：返回首页按钮与右上的档案标记并进主行，不再单独占一行
    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: header.toolsWorkflow ? 10 : 32
        anchors.rightMargin: header.toolsWorkflow ? 10 : 32
        anchors.topMargin: header.toolsWorkflow ? 8 : header.landingPresentation ? 16 : 0
        anchors.bottomMargin: header.toolsWorkflow ? 8 : header.landingPresentation ? 12 : 0
        spacing: header.toolsWorkflow ? 6 : 16
        ActionButton {
            objectName: header.landingPresentation ? "workspaceBackHome" : "workspaceBackHome"
            visible: header.landingPresentation
            compact: true
            label: I18n.language !== "" ? I18n.text("project.workspace.back_home") : ""
            onActivated: Shell.returnWorkspaceHome()
        }
        // 工具枢纽
        Item {
            id: toolsHubBackLink
            objectName: toolsHubBackLink.visible ? "workspaceBackHome" : ""
            visible: !header.landingPresentation && header.toolsWorkflow && !header.returnToWorkbench
            Layout.preferredWidth: toolsHubBackRow.implicitWidth
            Layout.preferredHeight: 24
            Layout.alignment: Qt.AlignVCenter
            Accessible.role: Accessible.Button
            Accessible.name: I18n.language !== "" ? I18n.text("production.home.title") : ""
            Row {
                id: toolsHubBackRow
                anchors.centerIn: parent
                spacing: 4
                Text {
                    text: "←"
                    textFormat: Text.PlainText
                    color: toolsHubBackHover.hovered ? Shell.theme.accentText : Shell.theme.textSecondary
                    font.pixelSize: 12
                    font.weight: Font.DemiBold
                }
                Text {
                    text: I18n.language !== "" ? I18n.text("nav.home") : ""
                    textFormat: Text.PlainText
                    color: toolsHubBackHover.hovered ? Shell.theme.accentText : Shell.theme.textSecondary
                    font.pixelSize: 12
                    font.weight: Font.DemiBold
                }
            }
            HoverHandler { id: toolsHubBackHover }
            MouseArea {
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: Shell.returnWorkspaceHome()
            }
        }
        Rectangle {
            Layout.preferredWidth: 1
            Layout.preferredHeight: 13
            color: Shell.theme.border
            Layout.alignment: Qt.AlignVCenter
            visible: toolsHubBackLink.visible
        }
        ActionButton {
            objectName: header.landingPresentation
                        || (header.toolsWorkflow && !header.returnToWorkbench) ? "" : "workspaceBackHome"
            visible: !header.landingPresentation
                     && !(header.toolsWorkflow && !header.returnToWorkbench)
            compact: header.toolsWorkflow
            label: I18n.language !== "" ? I18n.text(header.returnToWorkbench
                   ? "module.tools.voice.return" : "project.workspace.back_home") : ""
            onActivated: {
                if (header.returnToWorkbench) {
                    if (Shell.page === 7) header.projectListRequested()
                    else Shell.showRecentProjects()
                } else Shell.returnWorkspaceHome()
            }
        }
        ColumnLayout {
            visible: header.landingPresentation
            Layout.fillWidth: true
            spacing: 3
            Text {
                text: "01  /  PROJECTS"
                color: Shell.theme.accentText
                font.pixelSize: Shell.theme.fontMicro
                font.letterSpacing: 1.4
            }
            Text {
                Layout.fillWidth: true
                text: I18n.language !== "" ? I18n.text("home.card.project_title") : ""
                color: Shell.theme.text
                font.pixelSize: 22
                font.weight: Font.Bold
                elide: Text.ElideRight
            }
            Text {
                Layout.fillWidth: true
                text: I18n.language !== "" ? I18n.text("home.card.project_desc") : ""
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                elide: Text.ElideRight
            }
        }
        Text {
            visible: !header.landingPresentation
            Layout.fillWidth: true
            text: I18n.language !== "" ? I18n.text(header.workflow === "tools"
                  ? "home.card.tools_title" : "home.card.project_title") : ""
            textFormat: Text.PlainText
            color: Shell.theme.text
            font.pixelSize: header.toolsWorkflow ? 13 : 20
            font.weight: header.toolsWorkflow ? Font.Normal : Font.DemiBold
            elide: Text.ElideRight
        }
        ActionButton {
            id: managementButton
            Layout.alignment: header.landingPresentation ? Qt.AlignBottom : Qt.AlignVCenter
            objectName: "workspaceManage"
            compact: header.toolsWorkflow
            label: I18n.language !== "" ? I18n.text("project.workspace.manage") : ""
            onActivated: managementMenu.open()
            Menu {
                id: managementMenu
                y: managementButton.height
                MenuItem {
                    visible: header.toolsWorkflow
                    height: visible ? implicitHeight : 0
                    text: I18n.text("module.tools.voice.projects")
                    onTriggered: {
                        if (Shell.page === 7) header.projectListRequested()
                        else Shell.showRecentProjects()
                    }
                }
                MenuItem {
                    text: I18n.language !== "" ? I18n.text("project.workspace.open_existing") : ""
                    enabled: Shell.client.state === "ready" && !Shell.client.busy
                    onTriggered: openProjectDialog.open()
                }
                MenuItem {
                    objectName: "workspaceMigrateProject"
                    text: I18n.language !== "" ? I18n.text("components.migrate") : ""
                    enabled: Shell.client.state === "ready" && !Shell.client.busy
                             && Shell.client.openedPath !== "" && Shell.client.openedWorkflow === header.workflow
                             && !Shell.hasActiveWork
                    onTriggered: Shell.openMigrationTool(Shell.client.openedPath)
                }
            }
        }
        ActionButton {
            objectName: "workspaceOpenToolProject"
            visible: header.toolsWorkflow
            compact: true
            label: I18n.language !== "" ? I18n.text("project.workspace.tools_open") : ""
            enabled: Shell.client.state === "ready" && !Shell.client.busy
            onActivated: openProjectDialog.open()
        }
        ActionButton {
            id: toolsRecentButton
            objectName: "workspaceRecentTools"
            visible: header.toolsWorkflow
            compact: true
            label: I18n.language !== "" ? I18n.text("project.workspace.tools_recent") : ""
            onActivated: toolsRecentMenu.open()
            Menu {
                id: toolsRecentMenu
                y: toolsRecentButton.height
                MenuItem {
                    visible: toolsRecentMenu.count <= 1
                    height: visible ? implicitHeight : 0
                    enabled: false
                    text: I18n.language !== "" ? I18n.text("project.workspace.tools_empty_recent") : ""
                }
                Instantiator {
                    model: Shell.client.toolsRecentModel
                    delegate: MenuItem {
                        id: toolRecentEntry
                        required property int index
                        required property string path
                        required property string name
                        text: name
                        enabled: Shell.client.state === "ready" && !Shell.client.busy
                        ToolTip.visible: hovered
                        ToolTip.text: path
                        contentItem: Text {
                            text: toolRecentEntry.name
                            textFormat: Text.PlainText
                            color: toolRecentEntry.enabled ? Shell.theme.text : Shell.theme.textDisabled
                            font.pixelSize: 13
                            elide: Text.ElideRight
                            verticalAlignment: Text.AlignVCenter
                        }
                        onTriggered: Shell.openWorkspaceRecent(index, "tools")
                    }
                    onObjectAdded: function(index, object) {
                        toolsRecentMenu.insertItem(index + 1, object)
                    }
                    onObjectRemoved: function(index, object) {
                        toolsRecentMenu.removeItem(object)
                    }
                }
            }
        }
        ActionButton {
            objectName: "workspaceShowRecent"
            visible: !header.toolsWorkflow && header.recentButtonVisible
            label: I18n.language !== "" ? I18n.text("project.workspace.back_recent") : ""
            onActivated: {
                if (Shell.page === 7) header.projectListRequested()
                else Shell.showRecentProjects()
            }
        }
        ActionButton {
            objectName: "workspaceShowOverview"
            visible: !header.toolsWorkflow && header.overviewButtonVisible && Shell.client.openedPath !== ""
            label: I18n.language !== "" ? I18n.text("project.workspace.overview") : ""
            onActivated: Shell.showProjectOverview()
        }
        ActionButton {
            objectName: "workspaceNewProject"
            Layout.alignment: header.landingPresentation ? Qt.AlignBottom : Qt.AlignVCenter
            dossierPrimary: header.landingPresentation
            primary: !header.toolsWorkflow
            compact: header.toolsWorkflow
            label: I18n.language !== "" ? I18n.text("project.workspace.create") : ""
            enabled: Shell.client.state === "ready" && !Shell.client.busy
            onActivated: Shell.beginWorkspaceProject(header.workflow)
        }
    }
}
