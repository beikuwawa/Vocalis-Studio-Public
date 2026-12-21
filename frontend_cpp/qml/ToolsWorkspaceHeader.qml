// Native tools workbench order: project/actions, completion, tabs, page stack.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: header
    objectName: "toolsWorkspaceHeader"
    readonly property var controller: Shell.client.openedCategory === "air" ? Shell.air : Shell.land
    implicitHeight: body.implicitHeight + 21
    color: Shell.theme.bg

    ColumnLayout {
        id: body
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.leftMargin: 16
        anchors.rightMargin: 16
        anchors.topMargin: 12
        spacing: 9
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Text {
                Layout.fillWidth: true
                text: header.controller.projectLabel
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: 20
                font.weight: Font.DemiBold
                elide: Text.ElideRight
            }
            Text {
                text: I18n.language !== "" ? I18n.text(Shell.client.openedCategory === "air" ? "category.air" : "category.land") : ""
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: 13
            }
            FxButton {
                objectName: "workspaceOpenProducts"
                compact: true
                label: I18n.language !== "" ? I18n.text("workspace.tools.open_products") : ""
                enabled: Shell.audioSettings.loaded && Shell.audioSettings.exportRoot !== ""
                onActivated: Shell.openWorkspaceExports()
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: completion.text !== "" || detail.text !== ""
            spacing: 8
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Text {
                    id: completion
                    Layout.fillWidth: true
                    visible: text !== ""
                    text: header.controller.completionLabel
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                }
                Text {
                    id: detail
                    Layout.fillWidth: true
                    visible: text !== ""
                    text: header.controller.completionDetail
                    textFormat: Text.PlainText
                    color: Shell.theme.warning
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    ToolTip.visible: detailHover.hovered
                    ToolTip.text: text
                    HoverHandler { id: detailHover }
                }
            }
        }
    }
}
