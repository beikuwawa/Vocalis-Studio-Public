// Read-only component evidence and editable global training defaults.
//
// 本页两块内容已拆入「工具与组件」五页签管理器——
// 「组件调试」= 本机组件状态 / 模型能力 / 项目占用；「训练预设」= 全局默认训练预设。
// mode 只决定装载哪一块（各自一个 Loader，避免同名控件重复实例化）：
//   "all"     旧整页（directshot 取证用）
//   "debug"   组件调试页签
//   "presets" 训练预设页签
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: page
    property string mode: "all"
    objectName: page.mode === "presets" ? "" : "componentDebugPage"
    implicitHeight: content.implicitHeight
    function text(key) { return I18n.language !== "" ? I18n.text(key) : "" }
    Connections {
        target: Shell.settings
        function onTrainingPresetsSaved() { Shell.training.refreshWeightPolicy() }
    }

    component Note: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.Wrap
    }
    component Heading: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.text
        font.pixelSize: Shell.theme.fontSubtitle
        font.weight: Font.DemiBold
        wrapMode: Text.Wrap
    }
    component Card: Rectangle {
        id: card
        default property alias contents: body.data
        Layout.fillWidth: true
        implicitHeight: body.implicitHeight + 40
        color: Shell.theme.surface
        radius: 13
        border.color: Shell.theme.border
        border.width: 1
        ColumnLayout {
            id: body
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 20 }
            spacing: 14
        }
    }
    component ModelCapability: ColumnLayout {
        id: capability
        required property string caption
        required property string stateLabel
        required property string detail
        Layout.fillWidth: true
        Layout.alignment: Qt.AlignTop
        spacing: 4
        Note { text: capability.caption + " · " + capability.stateLabel; color: Shell.theme.text }
        Note { text: capability.detail; visible: text !== ""; wrapMode: Text.WrapAnywhere }
    }
    component PresetField: ColumnLayout {
        id: field
        property string version
        property string fieldKey
        property string caption
        Layout.fillWidth: true
        spacing: 7
        Note { text: field.caption }
        SpinBox {
            objectName: "preset_" + field.version + "_" + field.fieldKey
            Layout.fillWidth: true
            implicitWidth: 100
            editable: true
            wheelEnabled: false
            enabled: Shell.settings.loaded && !Shell.settings.busy
            from: Shell.settings.presetMinimum(field.version, field.fieldKey)
            to: Shell.settings.presetMaximum(field.version, field.fieldKey)
            value: { Shell.settings.presetsRevision; return Shell.settings.presetValue(field.version, field.fieldKey) }
            font.pixelSize: Shell.theme.fontBody
            palette.base: "white"
            palette.text: Shell.theme.text
            palette.button: Shell.theme.surfaceAlt
            palette.buttonText: Shell.theme.text
            palette.highlight: Shell.theme.accent
            background: Rectangle {
                color: "white"; radius: 7
                border.color: parent.activeFocus ? Shell.theme.accent : Shell.theme.border
                border.width: 1
            }
            textFromValue: function(value, locale) {
                return value === 0 && Shell.settings.presetAutomatic(field.version, field.fieldKey)
                    ? page.text("settings.components.automatic") : value.toLocaleString(locale, 'f', 0)
            }
            valueFromText: function(text, locale) {
                return text === page.text("settings.components.automatic") ? 0 : Number.fromLocaleString(locale, text)
            }
            onValueModified: Shell.settings.setPresetValue(field.version, field.fieldKey, value)
            Accessible.name: field.version + " " + field.caption
        }
    }
    component PresetGroup: ColumnLayout {
        id: group
        property string version
        property string modelName
        property string epochsKey
        property string saveKey
        property string batchKey
        Layout.fillWidth: true
        spacing: 12
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
        Heading { text: group.modelName; font.pixelSize: Shell.theme.fontBody }
        GridLayout {
            Layout.fillWidth: true
            columns: width < 330 ? 1 : 3
            columnSpacing: 12; rowSpacing: 12
            PresetField { version: group.version; fieldKey: group.epochsKey; caption: page.text("settings.components.epochs") }
            PresetField { version: group.version; fieldKey: group.saveKey; caption: page.text("settings.components.save_interval") }
            PresetField { version: group.version; fieldKey: group.batchKey; caption: page.text("settings.components.batch_size") }
        }
    }

    // 组件调试（本机状态 / 模型能力 / 项目占用）
    Component {
        id: debugSections
        ColumnLayout {
            width: parent ? parent.width : 0
            spacing: 20
            ColumnLayout {
                Layout.fillWidth: true; spacing: 8
                Text { text: "COMPONENTS & PRESETS"; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; font.letterSpacing: 1.6 }
                Heading { text: page.text("settings.components.debug_title"); font.pixelSize: 20 }
                Note { text: page.text("settings.components.debug_subtitle") }
            }
            FailureBar {
                Layout.fillWidth: true
                visible: Shell.components.errorLabel !== ""
                text: Shell.components.errorLabel
                actionLabel: Shell.settings.labelRetry
                actionEnabled: !Shell.components.busy
                onActionTriggered: Shell.components.reload()
            }
            Card {
                RowLayout {
                    Layout.fillWidth: true; spacing: 12
                    Heading { text: page.text("settings.components.local_status") }
                    FxButton {
                        objectName: "settingsRefreshComponents"
                        label: page.text("settings.refresh")
                        enabled: !Shell.components.busy && !Shell.components.toolsUsageBusy
                        onActivated: { Shell.components.reload(); Shell.components.refreshTools(true) }
                    }
                }
                Note { text: page.text("settings.components.registry_scope") }
                Note {
                    visible: Shell.components.items.count === 0
                    text: Shell.components.busy ? page.text("settings.components.reading") : page.text("settings.components.no_snapshot")
                }
                Repeater {
                    model: Shell.components.items
                    delegate: ColumnLayout {
                        id: componentRow
                        required property string toolId
                        required property string nameLabel
                        required property string stateLabel
                        required property string versionLabel
                        required property string pathLabel
                        required property string detailLabel
                        required property string sizeLabel
                        readonly property bool localSource: toolId === "vocalis.asr" || toolId.indexOf("vocalis.gsv.") === 0
                        Layout.fillWidth: true; spacing: 8
                        RowLayout {
                            Layout.fillWidth: true
                            Heading { text: nameLabel; font.pixelSize: Shell.theme.fontBody }
                            Text { text: stateLabel; textFormat: Text.PlainText; color: Shell.theme.accentText; font.pixelSize: Shell.theme.fontCaption }
                        }
                        Note {
                            visible: !componentRow.localSource || pathLabel !== ""
                            text: componentRow.localSource && versionLabel === "" ? sizeLabel
                                : (versionLabel !== "" ? versionLabel : page.text("settings.components.version_unknown")) + " · " + sizeLabel
                        }
                        Note { text: pathLabel; visible: !componentRow.localSource || text !== ""; color: Shell.theme.text; wrapMode: Text.WrapAnywhere }
                        Note { text: detailLabel; visible: text !== ""; wrapMode: componentRow.localSource ? Text.WrapAnywhere : Text.Wrap }
                        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
                    }
                }
                Note { text: Shell.components.toolsStatus }
            }
            Card {
                Heading { text: page.text("settings.components.models_title") }
                Note { text: page.text("settings.components.models_note") }
                Repeater {
                    model: Shell.components.modelRows
                    delegate: ColumnLayout {
                        id: modelRow
                        required property var modelData
                        Layout.fillWidth: true; spacing: 8
                        RowLayout {
                            Layout.fillWidth: true; spacing: 12
                            Heading { text: modelRow.modelData.version; font.pixelSize: Shell.theme.fontBody }
                            Text {
                                text: modelRow.modelData.stateLabel
                                textFormat: Text.PlainText
                                color: Shell.theme.accentText
                                font.pixelSize: Shell.theme.fontCaption
                            }
                        }
                        Note {
                            text: page.text("settings.components.source_title") + "  " + modelRow.modelData.sourcePath
                            visible: modelRow.modelData.sourcePath !== ""
                            color: Shell.theme.text
                            wrapMode: Text.WrapAnywhere
                        }
                        GridLayout {
                            visible: modelRow.modelData.sourcePath !== ""
                            Layout.fillWidth: true
                            columns: width < 480 ? 1 : 2
                            columnSpacing: 16; rowSpacing: 8
                            ModelCapability {
                                caption: page.text("nav.training")
                                stateLabel: modelRow.modelData.trainingLabel
                                detail: modelRow.modelData.trainingDetail
                            }
                            ModelCapability {
                                caption: page.text("settings.components.inference_title")
                                stateLabel: modelRow.modelData.inferenceLabel
                                detail: modelRow.modelData.inferenceDetail
                            }
                        }
                        Note {
                            visible: modelRow.modelData.missingLabel !== ""
                            text: page.text("settings.components.resource_missing") + "\n" + modelRow.modelData.missingLabel
                            color: Shell.theme.danger
                            wrapMode: Text.WrapAnywhere
                        }
                        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
                    }
                }
                Note { text: page.text("settings.components.models_no_execution") }
            }
            Card {
                Heading { text: page.text("settings.components.project_title") }
                FxComboBox {
                    objectName: "settingsUsageProject"
                    Layout.fillWidth: true
                    model: Shell.components.projectOptions
                    currentIndex: Shell.components.projectIndex
                    label: currentIndex >= 0 && currentIndex < model.length ? model[currentIndex] : ""
                    onActivated: function(index) { Shell.components.selectProject(index) }
                }
                Note { text: Shell.components.projectPath; color: Shell.theme.text; wrapMode: Text.WrapAnywhere }
                Note { text: Shell.components.projectStatus }
                RowLayout {
                    Layout.fillWidth: true
                    FxButton { objectName: "settingsMeasureProject"; label: page.text("settings.components.refresh_usage"); enabled: Shell.components.projectPath !== "" && !Shell.components.projectUsageBusy; onActivated: Shell.components.measureProject(true) }
                    FxButton { objectName: "settingsCancelUsage"; label: Shell.settings.labelCancel; enabled: Shell.components.projectUsageBusy; onActivated: Shell.components.cancelProject() }
                    Item { Layout.fillWidth: true }
                }
                Note { text: page.text("settings.components.usage_note") }
            }
            Item { Layout.fillWidth: true; Layout.preferredHeight: 12 }
        }
    }

    // 训练预设（全局默认训练参数）
    Component {
        id: presetSections
        ColumnLayout {
            width: parent ? parent.width : 0
            spacing: 20
            ColumnLayout {
                Layout.fillWidth: true; spacing: 8
                Heading { text: page.text("settings.components.presets_title"); font.pixelSize: 20 }
                Note { text: page.text("settings.components.presets_note") }
            }
            Card { WeightSaveSettings { Layout.fillWidth: true } }
            GridLayout {
                id: presetGrid
                objectName: "componentPresetGrid"
                Layout.fillWidth: true
                columns: width < 840 ? 1 : 2
                columnSpacing: 20; rowSpacing: 20
                Repeater {
                    model: Shell.settings.presetVersions
                    delegate: Card {
                        id: versionCard
                        required property string modelData
                        Layout.alignment: Qt.AlignTop
                        RowLayout {
                            Layout.fillWidth: true; spacing: 12
                            Heading { text: versionCard.modelData }
                            FxButton {
                                compact: true
                                label: page.text("settings.components.reset_version")
                                enabled: Shell.settings.loaded && !Shell.settings.busy
                                onActivated: Shell.settings.resetTrainingPreset(versionCard.modelData)
                            }
                        }
                        PresetGroup { version: versionCard.modelData; modelName: "GPT"; epochsKey: "gpt_epochs"; saveKey: "gpt_save_every"; batchKey: "batch_gpt" }
                        PresetGroup { version: versionCard.modelData; modelName: "SoVITS"; epochsKey: "sovits_epochs"; saveKey: "sovits_save_every"; batchKey: "batch_sovits" }
                        Note { text: Shell.components.batchRecommendations[versionCard.modelData] || ""; visible: text !== "" }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 16
                Note { text: Shell.settings.statusText }
                PrimaryButton {
                    objectName: "settingsSaveTrainingPresets"
                    label: page.text("settings.components.save_all_presets")
                    enabled: Shell.settings.loaded && !Shell.settings.busy && Shell.settings.presetsDirty
                    onActivated: Shell.settings.saveTrainingPresets()
                }
            }
            Item { Layout.fillWidth: true; Layout.preferredHeight: 12 }
        }
    }

    ColumnLayout {
        id: content
        objectName: page.mode === "presets" ? "" : "componentDebugContent"
        width: page.width
        spacing: 20

        Loader {
            id: debugSectionsLoader
            Layout.fillWidth: true
            visible: active
            active: page.mode !== "presets"
            Layout.preferredHeight: item ? item.implicitHeight : 0
            sourceComponent: debugSections
        }
        Loader {
            id: presetSectionsLoader
            Layout.fillWidth: true
            visible: active
            active: page.mode !== "debug"
            Layout.preferredHeight: item ? item.implicitHeight : 0
            sourceComponent: presetSections
        }
    }
}
