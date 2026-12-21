import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

ColumnLayout {
    id: panel
    required property var controller
    required property string kind
    required property var plannedRows
    readonly property var snapshot: controller.weightsSnapshot[kind] || ({})
    readonly property bool busy: snapshot.busy === true
    readonly property var rows: (snapshot.rows || []).filter(row => row.exists)
    readonly property bool filtering: snapshot.can_filter === true
    // task.weights.get already ranks the completed task's real three-epoch ranges.
    readonly property var extras: filtering ? rows.filter(row => !row.planned) : []
    property bool expanded: false
    onVisibleChanged: if (!visible) expanded = false
    readonly property string identity: String(snapshot.task_id || "") + "|" + rows.map(function(row) { return row.id + ":" + row.exists + ":" + row.protected + ":" + row.retained }).join("|")
    property var retained: []
    readonly property var pending: rows.filter(function(row) { return row.exists && !row.protected && panel.retained.indexOf(row.id) < 0 })
    onIdentityChanged: {
        confirmation.close()
        expanded = false
        const draft = snapshot.pending_keep_ids
        retained = rows.filter(function(row) {
            return row.exists && (row.protected || (draft ? draft.indexOf(row.id) >= 0 : row.retained))
        }).map(function(row) { return row.id })
    }
    spacing: 9
    visible: plannedRows.length > 0 || extras.length > 0 || !!snapshot.error
    function t(key) { return I18n.text("training.weights." + key) }
    function number(value) { return value === null || value === undefined ? "—" : Number(value).toPrecision(7) }
    function select(id, checked) {
        var next = retained.slice()
        if (checked && next.indexOf(id) < 0) next.push(id)
        if (!checked) next = next.filter(function(value) { return value !== id })
        retained = next
        controller.editWeightSelection(kind, next)
    }
    Text {
        Layout.fillWidth: true
        text: panel.t("candidates")
        color: Shell.theme.text; font.pixelSize: Shell.theme.fontBody; font.weight: Font.DemiBold
    }
    Text {
        Layout.fillWidth: true
        visible: panel.filtering
        text: panel.t(snapshot.metric === "total_loss" ? "stability_total" : "stability_g")
        color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap
    }
    FxButton {
        objectName: "trainingOtherWeights"
        visible: panel.extras.length > 0
        compact: true
        label: (panel.expanded ? qsTr("收起其他模型") : qsTr("展开其他模型")) + "  (" + panel.extras.length + ")"
        onActivated: panel.expanded = !panel.expanded
    }
    ListView {
        id: list
        objectName: "trainingWeightCandidates"
        Layout.fillWidth: true
        Layout.preferredHeight: Math.min(contentHeight, 290)
        clip: true; spacing: 5
        model: panel.expanded ? panel.plannedRows.concat(panel.extras) : panel.plannedRows
        ScrollBar.vertical: ScrollBar { }
        delegate: Rectangle {
            id: candidate
            required property var modelData
            width: list.width - 12
            implicitHeight: details.implicitHeight + 18
            color: Shell.theme.surfaceAlt; radius: 7; border.color: Shell.theme.border
            ColumnLayout {
                id: details
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 9 }
                spacing: 5
                RowLayout {
                    Layout.fillWidth: true
                    CheckBox {
                        objectName: "trainingKeepEpoch" + candidate.modelData.epoch
                        visible: panel.filtering
                        checked: panel.retained.indexOf(candidate.modelData.id) >= 0
                        enabled: !panel.busy && !candidate.modelData.protected
                        palette.highlight: Shell.theme.accent
                        onToggled: panel.select(candidate.modelData.id, checked)
                        Accessible.name: panel.t("keep") + " Epoch " + candidate.modelData.epoch
                    }
                    Text { text: "Epoch " + candidate.modelData.epoch; color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption; font.weight: Font.DemiBold }
                    Text { Layout.fillWidth: true; text: "Loss " + panel.number(candidate.modelData.loss); color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption }
                    Text {
                        text: candidate.modelData.saved ? (candidate.modelData.protected ? panel.t("protected") : panel.t("saved")) : panel.t("not_saved")
                        color: candidate.modelData.saved ? Shell.theme.accentText : Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                    }
                }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    visible: panel.filtering
                    text: candidate.modelData.rank === null || candidate.modelData.rank === undefined ? panel.t("insufficient")
                          : panel.t("range") + " " + panel.number(candidate.modelData.stability) + " · " + panel.t("rank") + " " + candidate.modelData.rank
                    color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro
                }
                Text {
                    Layout.fillWidth: true; visible: text !== ""
                    text: candidate.modelData.path || ""; textFormat: Text.PlainText
                    elide: Text.ElideMiddle; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro
                    HoverHandler { id: pathHover }
                    ToolTip.visible: pathHover.hovered
                    ToolTip.text: text
                }
            }
        }
    }
    Text {
        Layout.fillWidth: true; visible: text !== ""
        text: panel.snapshot.error || ""; textFormat: Text.PlainText
        color: Shell.theme.failure; font.pixelSize: Shell.theme.fontCaption; wrapMode: Text.Wrap
    }
    Text {
        Layout.fillWidth: true; visible: text !== ""
        text: snapshot.retention ? I18n.text("training.weights.cleanup_result", {
            deleted: (snapshot.retention.deleted || []).length, retained: snapshot.retention.retained}) : ""
        textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.WrapAnywhere
    }
    Text {
        Layout.fillWidth: true
        visible: text !== ""
        text: snapshot.retention && (snapshot.retention.failed || []).length > 0
              ? I18n.text("training.weights.cleanup_failed", {count: snapshot.retention.failed.length}) + "\n"
                + snapshot.retention.failed.map(function(row) { return "Epoch " + row.epoch + " · " + row.path + "\n" + row.error }).join("\n")
              : ""
        textFormat: Text.PlainText; color: Shell.theme.failure; font.pixelSize: Shell.theme.fontCaption; wrapMode: Text.WrapAnywhere
    }
    Text {
        Layout.fillWidth: true
        visible: text !== ""
        text: snapshot.retention && snapshot.retention.metadata_error
              ? I18n.text("training.weights.cleanup_record_failed", {detail: snapshot.retention.metadata_error}) : ""
        textFormat: Text.PlainText; color: Shell.theme.failure; font.pixelSize: Shell.theme.fontCaption; wrapMode: Text.WrapAnywhere
    }
    RowLayout {
        visible: panel.filtering
        Layout.fillWidth: true
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap
            text: I18n.text("training.weights.count", {keep: panel.retained.length, remove: panel.pending.length})
            color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption
        }
        FxButton {
            objectName: "trainingWeightReview"
            label: panel.t("review_selection")
            enabled: !panel.busy && panel.retained.length > 0
            onActivated: confirmation.open()
        }
    }
    // 布局静态检查不把宿主内的 Popup 当布局项，避免误报
    Item {
    Layout.preferredWidth: 0
    Layout.preferredHeight: 0
    Popup {
        id: confirmation
        objectName: "weightRetentionConfirmation"
        parent: Overlay.overlay
        modal: true; focus: true
        anchors.centerIn: parent
        width: Math.min(600, parent ? parent.width - 40 : 600)
        padding: 20
        closePolicy: Popup.CloseOnEscape
        background: Rectangle { color: Shell.theme.surface; border.color: Shell.theme.border; radius: Shell.theme.radiusLg }
        contentItem: ColumnLayout {
            spacing: 14
            Text { Layout.fillWidth: true; text: panel.t("confirm_title"); color: Shell.theme.text; font.pixelSize: Shell.theme.fontSubtitle; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: panel.t(panel.pending.length > 0 ? "confirm_hint" : "keep_all_hint"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption; wrapMode: Text.Wrap }
            ScrollView {
                Layout.fillWidth: true; Layout.preferredHeight: Math.min(files.implicitHeight, 260)
                TextArea {
                    id: files; readOnly: true; textFormat: TextEdit.PlainText; wrapMode: TextEdit.WrapAnywhere
                    text: panel.pending.map(function(row) { return "Epoch " + row.epoch + " · " + row.path }).join("\n")
                    color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption
                    background: Rectangle { color: Shell.theme.surfaceAlt; radius: 6 }
                }
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                FxButton { id: cancelButton; objectName: "trainingWeightCancel"; label: I18n.text("common.cancel"); onActivated: confirmation.close() }
                PrimaryButton {
                    objectName: "trainingWeightKeep"
                    label: panel.t(panel.pending.length > 0 ? "confirm_keep" : "keep")
                    onActivated: { panel.controller.retainWeights(panel.kind, panel.retained); confirmation.close() }
                }
            }
        }
        onOpened: cancelButton.forceActiveFocus()
    }
    }
}
