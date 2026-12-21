// One shared host for recent-project relocation and explicit same-ID choice.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import Vocalis 1.0

Item {
    id: host
    objectName: "projectLocationDialogs"
    required property var client
    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    FileDialog {
        id: descriptorDialog
        objectName: "projectRelocationFileDialog"
        title: host.tr("project.location.select_title")
        fileMode: FileDialog.OpenFile
        nameFilters: [host.tr("project.location.descriptor_filter")]
        currentFolder: host.client.projectRelocationFolder
        onAccepted: host.client.relocateProject(selectedFile)
        onRejected: host.client.cancelProjectLocation()
    }
    // 弹窗外壳用 FxDialog；NoAutoClose 的取消语义
    FxDialog {
        id: confirmation
        objectName: "projectLocationConfirmation"
        width: Math.min(620, (parent ? parent.width : 652) - 32)
        closePolicy: Popup.NoAutoClose
        visible: host.client.projectLocationConfirmVisible
        title: host.tr("project.location.confirm_title")
        onOpened: cancelButton.forceActiveFocus()
        onEscapePressed: host.client.cancelProjectLocation()
        ScrollView {
            id: messageScroll
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(320, message.implicitHeight + 8)
            contentWidth: availableWidth
            clip: true
            Text {
                id: message
                width: messageScroll.availableWidth
                text: host.client.projectLocationConfirmationText
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.WrapAnywhere
            }
        }
        actions: [
            PrimaryButton {
                id: cancelButton
                objectName: "projectLocationCancel"
                label: host.tr("project.location.cancel")
                enabled: !host.client.busy
                onActivated: host.client.cancelProjectLocation()
            },
            FxButton {
                objectName: "projectLocationAccept"
                label: host.tr("project.location.accept")
                enabled: !host.client.busy
                onActivated: host.client.confirmProjectLocation()
            }
        ]
    }
    Connections {
        target: host.client
        function onProjectLocationSelectionRequested() { descriptorDialog.open() }
        function onProjectLocationConfirmationRequested() { Qt.callLater(function() { cancelButton.forceActiveFocus() }) }
    }
}
