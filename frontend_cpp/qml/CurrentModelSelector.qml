import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

ColumnLayout {
    id: panel
    readonly property var controller: Shell.infer
    readonly property var external: controller.modelSelection.external || ({})
    spacing: Shell.theme.spaceSm

    function tr(key, values) { return I18n.language !== "" ? I18n.text(key, values || {}) : "" }
    function candidateLabel(item) {
        const epoch = item.epoch > 0 ? "Epoch " + item.epoch : tr("flow.models.epoch_unknown")
        const source = item.task_id ? tr("flow.models.source", {task: item.task_id.substring(0, 8)}) : ""
        return item.version + " · " + epoch + (source ? " · " + source : "")
    }

    Text {
        Layout.fillWidth: true
        text: panel.tr("flow.models.current")
        color: Shell.theme.text
        font.pixelSize: Shell.theme.fontBody
        font.weight: Font.DemiBold
    }
    ColumnLayout {
        Layout.fillWidth: true
        visible: !!panel.external.configured
        spacing: Shell.theme.spaceXs
        Text {
            text: panel.tr("flow.models.external.source")
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
        }
        Repeater {
            model: panel.external.configured ? ["gpt", "sovits"] : []
            delegate: Text {
                required property string modelData
                readonly property string path: panel.external[modelData + "_path"] || ""
                objectName: "currentModelExternal_" + modelData
                Layout.fillWidth: true
                text: (modelData === "gpt" ? "GPT" : "SoVITS") + " · " + path.replace(/\\/g, "/").split("/").pop()
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                elide: Text.ElideRight
                HoverHandler { id: pathHover }
                ToolTip.visible: pathHover.hovered && path !== ""
                ToolTip.text: path
            }
        }
    }
    Repeater {
        model: panel.external.configured ? [] : ["gpt", "sovits"]
        delegate: ColumnLayout {
            id: roleGroup
            required property string modelData
            readonly property var candidates: panel.controller.modelSelection[modelData] || []
            readonly property string selectedId: panel.controller.modelSelection["selected_" + modelData] || ""
            readonly property int selectedIndex: candidates.findIndex(item => item.id === selectedId)
            readonly property string roleLabel: modelData === "gpt" ? "GPT" : "SoVITS"
            Layout.fillWidth: true
            spacing: Shell.theme.spaceXs
            Text {
                text: roleGroup.roleLabel
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
            }
            FxComboBox {
                objectName: "currentModel_" + roleGroup.modelData
                Layout.fillWidth: true
                accessibleName: panel.tr("flow.models.current") + " · " + roleGroup.roleLabel
                model: roleGroup.candidates.map(item => panel.candidateLabel(item))
                currentIndex: roleGroup.selectedIndex
                label: currentIndex >= 0 ? model[currentIndex] : panel.tr("flow.models.choose")
                enabled: panel.controller.hasSession && !panel.controller.modelSelecting && model.length > 0
                onActivated: panel.controller.selectModel(roleGroup.modelData, index)
                HoverHandler { id: modelHover }
                ToolTip.visible: modelHover.hovered && roleGroup.selectedIndex >= 0
                ToolTip.text: roleGroup.selectedIndex >= 0
                    ? roleGroup.candidates[roleGroup.selectedIndex].task_id + "\n" + roleGroup.candidates[roleGroup.selectedIndex].path : ""
            }
        }
    }
    Text {
        Layout.fillWidth: true
        visible: text !== ""
        text: panel.controller.modelSelectionError
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        color: Shell.theme.failure
        font.pixelSize: Shell.theme.fontCaption
    }
}
