pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic
import Vocalis 1.0

Item {
    id: page
    property var modelEditor
    property var entries: []
    property var project: null
    property string selectedId
    property string operation
    property bool savingIndex: false
    property string problem
    readonly property bool busy: operation !== ""
    readonly property bool editing: project !== null
    implicitHeight: listing.implicitHeight

    function request(op, payload) {
        if (busy) return
        problem = ""
        savingIndex = false
        operation = op
        if (editing) payload.id = project.id
        Shell.tools.patchRequest(op, payload)
    }
    function beginCreate() {
        problem = ""
        nameField.clear()
        create.open()
    }
    function leaveProject() {
        if (busy || create.visible) return
        if (work.item && work.item.confirmLeave()) return
        finishLeave()
    }
    function finishLeave() {
        Shell.tools.patchPlayer.clear()
        project = null
        request("list", {})
    }
    Component.onCompleted: request("list", {})
    Component.onDestruction: Shell.tools.patchPlayer.clear()
    Connections {
        target: Shell.tools
        function onPatchState(state) {
            const op = state.operation
            if (op !== page.operation || state.phase === "starting") return
            if (state.phase === "running") {
                page.savingIndex = state.stage === "indexed"
                return
            }
            page.savingIndex = false
            page.operation = ""
            if (state.phase !== "done") {
                page.problem = state.phase === "cancelled" ? qsTr("已取消") : (state.detail || state.error_code)
                if (work.item) work.item.requestFailed(op)
                return
            }
            const r = state.result
            if (op === "list") {
                page.entries = r.projects
                page.problem = r.warning || ""
            } else if (op === "create" || op === "open") {
                if (create.visible) create.close()
                page.selectedId = r.id
                page.project = r
            } else if (work.item) work.item.accept(op, r)
        }
    }

    Rectangle {
        id: listing
        visible: !page.editing
        width: parent.width
        height: implicitHeight
        implicitHeight: column.implicitHeight + 52
        radius: Shell.theme.radiusMd
        color: Shell.theme.surface
        border.color: Shell.theme.border
        Column {
            id: column
            x: 28; y: 24; width: parent.width - x * 2; spacing: 14
            Text { text: qsTr("项目"); font.pixelSize: 20; font.weight: Font.DemiBold; color: Shell.theme.text }
            Rectangle {
                width: parent.width
                height: head.height + Math.max(1, page.entries.length) * 60 + 2
                radius: Shell.theme.radiusMd; border.color: Shell.theme.border; color: Shell.theme.surface
                Rectangle {
                    id: head
                    x: 1; y: 1; width: parent.width - 2; height: 32
                    color: Shell.theme.surfaceAlt
                    topLeftRadius: parent.radius; topRightRadius: parent.radius
                    Row {
                        anchors.verticalCenter: parent.verticalCenter; x: 16
                        Repeater {
                            model: [qsTr("项目"), qsTr("范围"), qsTr("上次步骤"), qsTr("最近打开")]
                            Text {
                                required property int index
                                required property string modelData
                                width: [head.width - 332, 76, 100, 124][index]
                                text: modelData; color: Shell.theme.textSecondary
                                font.pixelSize: 11; font.weight: Font.DemiBold
                            }
                        }
                    }
                }
                Text {
                    visible: !page.entries.length
                    anchors.horizontalCenter: parent.horizontalCenter
                    y: 54; text: page.busy ? qsTr("正在读取项目…") : qsTr("暂无更新项目，点击上方「＋ 新建」开始。")
                    color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontBody
                }
                ListView {
                    x: 1; y: 33; width: parent.width - 2; height: page.entries.length * 60
                    interactive: false
                    model: page.entries
                    delegate: AbstractButton {
                        id: cell
                        required property int index
                        required property var modelData
                        objectName: "patchProject" + index
                        width: head.width; height: 60; hoverEnabled: true
                        readonly property bool selected: page.selectedId ? page.selectedId === modelData.id : index === 0
                        enabled: !page.busy
                        onClicked: page.request("open", {id: modelData.id})
                        Keys.onReturnPressed: clicked()
                        HoverHandler { cursorShape: Qt.PointingHandCursor }
                        background: Rectangle {
                            color: cell.selected ? Shell.theme.tint : cell.hovered ? Shell.theme.hover : "transparent"
                            Rectangle { width: parent.width; height: 1; color: Shell.theme.border }
                            Rectangle { visible: cell.selected; width: 2; height: parent.height; color: Shell.theme.accent }
                        }
                        Row {
                            x: 16; anchors.verticalCenter: parent.verticalCenter
                            Column {
                                width: head.width - 332; spacing: 3
                                Text { width: parent.width - 14; textFormat: Text.PlainText; text: cell.modelData.name; elide: Text.ElideRight; font.pixelSize: 14; font.weight: Font.DemiBold; color: Shell.theme.text }
                                Text { width: parent.width - 14; text: cell.modelData.path; elide: Text.ElideMiddle; font.pixelSize: 11; color: Shell.theme.textSecondary }
                            }
                            Text { anchors.verticalCenter: parent.verticalCenter; width: 76; text: ({"air":"空战","land":"陆战"})[cell.modelData.category] || "待选择"; font.pixelSize: 12; color: Shell.theme.textSecondary }
                            Text { anchors.verticalCenter: parent.verticalCenter; width: 100; text: ["","选择音频","核对差异","补齐音频","校对与打包"][cell.modelData.stage]; font.pixelSize: 12; color: Shell.theme.text }
                            Text { anchors.verticalCenter: parent.verticalCenter; width: 124; text: cell.modelData.opened.slice(0,16).replace("T"," "); font.pixelSize: 12; color: Shell.theme.textSecondary }
                        }
                    }
                }
            }
            Text { visible: text.length > 0; width: parent.width; wrapMode: Text.Wrap; text: page.problem; color: Shell.theme.danger }
        }
    }
    FxDialog {
        id: create
        parent: Overlay.overlay
        title: qsTr("新建语音包更新项目")
        closePolicy: page.busy ? Popup.NoAutoClose : Popup.CloseOnEscape
        onOpened: nameField.forceActiveFocus()
        function submit() {
            if (nameField.text.trim() && !page.busy) page.request("create", {name: nameField.text.trim()})
        }
        FxTextField {
            objectName: "patchName"; id: nameField
            Layout.fillWidth: true; placeholderText: qsTr("项目名")
            onAccepted: create.submit()
        }
        Text { Layout.fillWidth: true; visible: !!text; text: page.problem; color: Shell.theme.danger; wrapMode: Text.Wrap }
        actions: [
            FxButton { label: qsTr("取消"); enabled: !page.busy; onActivated: create.close() },
            PrimaryButton { objectName: "patchCreate"; label: qsTr("创建"); enabled: !!nameField.text.trim() && !page.busy; onActivated: create.submit() }
        ]
    }
    Loader {
        id: work
        active: page.editing
        anchors.fill: parent
        sourceComponent: PatchWorkflow {
            owner: page
            initial: page.project
        }
    }
}
