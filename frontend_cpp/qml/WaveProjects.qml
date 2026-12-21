pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: section
    objectName: "waveProjectsPanel"
    signal projectRequested(string projectId, string name)
    property string selectedId: ""
    readonly property int inset: width >= 750 ? 32 : 20
    implicitHeight: table.y + table.height + inset
    color: Shell.theme.surface
    radius: Shell.theme.radiusMd
    border.color: Shell.theme.border

    function beginCreate() {
        nameInput.clear()
        dialog.submitted = false
        dialog.open()
    }
    function recordOpened(projectId) { store.recordOpened(projectId) }
    function openRow(projectId, name) {
        selectedId = projectId
        projectRequested(projectId, name)
    }

    WaveProjectStore {
        id: store
        onCreated: function(projectId, name) {
            dialog.close()
            if (section.visible) section.openRow(projectId, name)
        }
    }
    Text {
        id: title
        x: section.inset; y: 24
        text: qsTr("项目")
        font.pixelSize: 20
        font.weight: Font.DemiBold
        color: Shell.theme.text
    }

    // Keep the project-management table's columns and typography independent
    // of the speech-project discovery, completion and audit model.
    component Heading: Text {
        anchors.verticalCenter: parent.verticalCenter
        font.pixelSize: 10; font.weight: Font.Bold; font.letterSpacing: 0.6
        textFormat: Text.PlainText
        color: Shell.theme.textDisabled
    }
    Rectangle {
        id: table
        x: section.inset; y: title.y + title.height + 16
        width: parent.width - 2 * x
        height: header.height + Math.max(1, rows.count) * 56 + 2
        radius: Shell.theme.radiusMd
        color: Shell.theme.surface
        border.color: Shell.theme.border
        readonly property int pad: width < 460 ? 10 : 16
        readonly property int categoryWidth: width >= 650 ? 116 : 74
        readonly property int timeWidth: 96
        readonly property real projectWidth: Math.max(0, width - 2 - 2 * pad - categoryWidth - timeWidth - 20)

        Rectangle {
            id: header
            x: 1; y: 1; width: parent.width - 2; height: 32
            color: Shell.theme.surfaceAlt
            topLeftRadius: table.radius
            topRightRadius: table.radius
            Row {
                anchors.fill: parent
                anchors.leftMargin: table.pad
                spacing: 10
                Heading { width: table.projectWidth; text: I18n.text("project.workspace.table.project") }
                Heading { width: table.categoryWidth; text: I18n.text("project.workspace.category") }
                Heading { width: table.timeWidth; text: I18n.text("project.workspace.table.last_opened") }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: Shell.theme.border }
        }
        Text {
            visible: !rows.count
            anchors.horizontalCenter: parent.horizontalCenter
            y: header.height + (56 - height) / 2
            text: store.busy ? qsTr("正在读取项目…") : qsTr("暂无项目，点击上方「＋ 新建」开始。")
            font.pixelSize: Shell.theme.fontBody
            color: Shell.theme.textSecondary
        }
        Column {
            x: 1; y: header.y + header.height
            width: parent.width - 2
            Repeater {
                id: rows
                model: store.projects
                delegate: AbstractButton {
                    id: row
                    required property int index
                    required property var modelData
                    readonly property bool selected: section.selectedId ? modelData.id === section.selectedId : index === 0
                    objectName: "waveProjectCard" + index
                    width: table.width - 2; height: 56
                    hoverEnabled: true
                    padding: 0
                    text: modelData.name
                    Accessible.name: text
                    Accessible.selected: selected
                    onClicked: section.openRow(modelData.id, text)
                    Keys.onReturnPressed: clicked()
                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                    background: Rectangle {
                        color: row.selected ? Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g, Shell.theme.accent.b, 0.10)
                                            : row.hovered ? Shell.theme.hover : "transparent"
                        bottomLeftRadius: row.index === rows.count - 1 ? table.radius : 0
                        bottomRightRadius: bottomLeftRadius
                        border.color: row.visualFocus ? Shell.theme.focusRing : "transparent"
                        Rectangle { visible: row.selected; width: 2; height: parent.height; color: Shell.theme.accent }
                        Rectangle {
                            visible: row.index < rows.count - 1
                            anchors.bottom: parent.bottom; width: parent.width; height: 1
                            color: Shell.theme.border
                        }
                    }
                    contentItem: Row {
                        leftPadding: table.pad; spacing: 10
                        Column {
                            width: table.projectWidth
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2
                            Text {
                                width: parent.width
                                text: row.text; textFormat: Text.PlainText
                                elide: Text.ElideRight
                                color: Shell.theme.text
                                font.pixelSize: 13; font.weight: Font.DemiBold
                            }
                            Text {
                                width: parent.width
                                text: row.modelData.path; textFormat: Text.PlainText
                                elide: Text.ElideMiddle
                                color: Shell.theme.textDisabled
                                font.pixelSize: 11; font.family: "Consolas"
                                ToolTip.visible: truncated && row.hovered
                                ToolTip.text: text
                                ToolTip.delay: 600
                            }
                        }
                        Item {
                            width: table.categoryWidth; height: parent.height
                            Rectangle {
                                anchors.verticalCenter: parent.verticalCenter
                                width: category.implicitWidth + 14; height: 18
                                radius: 4; color: "#f6faf7"; border.color: "#cfe2d3"
                                Text {
                                    id: category
                                    anchors.centerIn: parent
                                    text: "W.A.V.E."
                                    font.pixelSize: 9; font.weight: Font.Bold
                                    font.family: "Consolas"; font.letterSpacing: 0.9
                                    color: Shell.theme.success
                                }
                            }
                        }
                        Text {
                            width: table.timeWidth
                            anchors.verticalCenter: parent.verticalCenter
                            text: row.modelData.lastOpenedLabel || "—"
                            font.pixelSize: 11; font.family: "Consolas"
                            color: Shell.theme.textDisabled
                        }
                    }
                }
            }
        }
    }

    FxDialog {
        id: dialog
        parent: Overlay.overlay
        title: qsTr("新建 W.A.V.E. Remix 项目")
        property bool submitted: false
        readonly property bool saving: submitted && store.busy
        closePolicy: saving ? Popup.NoAutoClose : Popup.CloseOnEscape
        onEscapePressed: if (!saving) close()
        onOpened: nameInput.forceActiveFocus()
        function submit() {
            if (!confirm.enabled) return
            submitted = true
            store.createProject(nameInput.text)
        }
        FxTextField {
            id: nameInput
            objectName: "waveProjectNameInput"
            Layout.fillWidth: true
            placeholderText: qsTr("项目名")
            Accessible.name: placeholderText
            readOnly: dialog.saving
            onTextEdited: dialog.submitted = false
            onAccepted: dialog.submit()
        }
        Text {
            visible: dialog.submitted && text.length > 0
            Layout.fillWidth: true
            text: store.error
            wrapMode: Text.Wrap
            color: Shell.theme.danger
            font.pixelSize: Shell.theme.fontCaption
        }
        actions: [
            FxButton {
                objectName: "waveProjectCancel"
                label: qsTr("取消")
                enabled: !dialog.saving
                onActivated: dialog.close()
            },
            PrimaryButton {
                id: confirm
                objectName: "waveProjectConfirm"
                label: dialog.saving ? qsTr("创建中…") : qsTr("创建")
                enabled: !store.busy && nameInput.text.trim().length > 0
                onActivated: dialog.submit()
            }
        ]
    }
}
