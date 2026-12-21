import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Column {
    id: panel
    required property var controller
    property alias extraContent: extra.data
    readonly property var snapshot: controller.progressSnapshot
    readonly property bool isDataset: controller.selectedTaskRawKind.indexOf("dataset_") === 0
    readonly property int totalEpochs: Number(snapshot.total_epochs || 0)
    readonly property int completedEpochs: Number(snapshot.completed_epochs || 0)
    readonly property var completedEpochIds: snapshot.completed_epoch_ids || []
    readonly property string taskStatus: snapshot.status || ""
    readonly property bool preparing: taskStatus === "queued" || taskStatus === "preflighting"
    readonly property var segments: isDataset ? (snapshot.stages || []) : [
        {key: "prepare", state: preparing ? "active" : completedEpochs > 0 || taskStatus === "running" || taskStatus === "succeeded" ? "done" : "pending"},
        {key: "training", state: taskStatus === "succeeded" ? "done" : taskStatus === "running" || taskStatus === "cancelling" ? "active" : taskStatus === "failed" ? "failed" : "pending"},
        {key: "result", state: taskStatus === "succeeded" ? "done" : taskStatus === "failed" ? "failed" : taskStatus === "cancelled" || taskStatus === "interrupted" ? "cancelled" : "pending"}
    ]
    spacing: 8
    function t(key) { return I18n.text("training.progress." + key) }

    AbstractButton {
        id: toggle
        width: panel.width; implicitHeight: 34
        text: panel.t("title")
        Accessible.name: text + " · " + (panel.controller.progressExpanded ? panel.t("collapse") : panel.t("expand"))
        onClicked: panel.controller.progressExpanded = !panel.controller.progressExpanded
        background: Rectangle {
            radius: 7; color: toggle.hovered ? Shell.theme.tint : Shell.theme.surfaceAlt
            border.color: toggle.activeFocus ? Shell.theme.focusRing : Shell.theme.border
            Behavior on color { ColorAnimation { duration: Shell.theme.animationsEnabled ? 120 : 0 } }
        }
        contentItem: RowLayout {
            spacing: 8
            Text { Layout.leftMargin: 10; text: toggle.text; color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption; font.weight: Font.DemiBold }
            Text { Layout.fillWidth: true; horizontalAlignment: Text.AlignRight; elide: Text.ElideRight; text: panel.controller.selectedTaskProgressLabel; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro }
            Item {
                Layout.rightMargin: 10; implicitWidth: 12; implicitHeight: 12
                rotation: panel.controller.progressExpanded ? 180 : 0
                Behavior on rotation { NumberAnimation { duration: Shell.theme.animationsEnabled ? 140 : 0 } }
                Rectangle { x: 1; y: 5; width: 6; height: 1.5; rotation: 45; color: Shell.theme.accentText }
                Rectangle { x: 5; y: 5; width: 6; height: 1.5; rotation: -45; color: Shell.theme.accentText }
            }
        }
    }
    Item {
        width: panel.width
        height: panel.controller.progressExpanded ? body.implicitHeight : 0
        opacity: panel.controller.progressExpanded ? 1 : 0
        clip: true
        enabled: panel.controller.progressExpanded
        Behavior on height { NumberAnimation { duration: Shell.theme.animationsEnabled ? 180 : 0; easing.type: Easing.OutCubic } }
        Behavior on opacity { NumberAnimation { duration: Shell.theme.animationsEnabled ? 140 : 0; easing.type: Easing.OutCubic } }
        Column {
            id: body; width: parent.width; spacing: 12
            Row {
                width: parent.width; spacing: 8
                Repeater {
                    model: panel.segments
                    delegate: Rectangle {
                        required property var modelData
                        property string stateName: modelData.state === "running" ? "active" : modelData.state || "pending"
                        width: (body.width - Math.max(0, panel.segments.length - 1) * 8) / Math.max(1, panel.segments.length)
                        implicitHeight: segmentText.implicitHeight + 22
                        radius: 7
                        color: stateName === "active" ? Shell.theme.tint : stateName === "done" ? Shell.theme.surfaceAlt : Shell.theme.surface
                        border.color: stateName === "active" ? Shell.theme.accentHover : Shell.theme.border
                        Behavior on color { ColorAnimation { duration: Shell.theme.animationsEnabled ? 140 : 0 } }
                        Column {
                            id: segmentText
                            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 11 }
                            spacing: 5
                            Text { width: parent.width; text: panel.isDataset ? modelData.key : panel.t(modelData.key); color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption; font.weight: Font.DemiBold; wrapMode: Text.Wrap }
                            Text { width: parent.width; text: ["pending", "active", "done", "failed", "cancelled"].indexOf(stateName) >= 0 ? panel.t(stateName) : I18n.text("training.task.status." + stateName); color: stateName === "active" ? Shell.theme.accentPressed : Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
                        }
                    }
                }
            }
            Text {
                visible: panel.isDataset && !panel.segments.length
                width: parent.width; text: panel.t("waiting"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro
            }
            Flickable {
                visible: !panel.isDataset && panel.totalEpochs > 0
                width: parent.width; height: visible ? 22 : 0; contentWidth: epochPoints.implicitWidth; contentHeight: height
                clip: true; flickableDirection: Flickable.HorizontalFlick; boundsBehavior: Flickable.StopAtBounds
                Row {
                    id: epochPoints; spacing: 5
                    Repeater {
                        model: panel.totalEpochs
                        delegate: Rectangle {
                            required property int index
                            readonly property bool completed: panel.completedEpochIds.indexOf(index + 1) >= 0
                            width: 14; height: 14; radius: 7
                            color: completed ? Shell.theme.accent : Shell.theme.surfaceAlt
                            border.color: completed ? Shell.theme.accent : Shell.theme.borderStrong
                            Accessible.name: "Epoch " + (index + 1) + " · " + panel.t(completed ? "done" : "pending")
                        }
                    }
                }
            }
            Text {
                width: parent.width
                text: panel.controller.selectedTaskKind + " · " + panel.controller.selectedTaskStatus
                color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap
            }
            Column { id: extra; width: parent.width; spacing: 12 }
        }
    }
}
