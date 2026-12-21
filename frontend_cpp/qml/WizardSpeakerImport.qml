import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Popup {
    id: picker
    objectName: "wizardSpeakerImportPopup"
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(610, parent.width - 32)
    height: Math.min(550, parent.height - 32)
    padding: Shell.theme.spaceLg
    modal: true
    dim: true
    focus: true
    closePolicy: Popup.CloseOnEscape
    property string targetId: ""
    property var previous: ({})
    property string cardId: ""
    property bool includeModel: false
    property bool followModel: false
    readonly property var owner: Shell.projectWizard
    readonly property var source: owner.importSource
    readonly property bool hasSource: !!source.speaker_id
    readonly property bool versionAvailable: owner.ttsVersions.includes(source.version)
    readonly property bool canUseModel: hasSource && source.model_configured === true && versionAvailable
    readonly property var rows: {
        const all = []
        for (const project of owner.importProjects) {
            all.push({project})
            for (const speaker of project.speakers)
                all.push({project, speaker})
        }
        return all
    }
    function phrase(key, args) {
        return I18n.language !== "" ? I18n.text("project.wizard.reuse." + key, args || {}) : ""
    }
    function openFor(id, binding) {
        targetId = id
        previous = binding
        owner.openSpeakerImport(id)
        open()
    }
    function refresh() { owner.openSpeakerImport(targetId) }
    onAboutToHide: owner.closeSpeakerImport()
    Connections {
        target: picker.owner
        function onImportChanged() {
            if (!picker.hasSource) return
            const same = picker.previous.project_id === picker.source.project_id
                    && picker.previous.speaker_id === picker.source.speaker_id
                    && picker.previous.path === picker.source.path
            const chosen = same ? picker.previous.card_id : picker.source.selected_card_id
            picker.cardId = picker.source.cards.some(card => card.id === chosen) ? chosen : ""
            picker.includeModel = picker.canUseModel && (!same || picker.previous.include_model)
            picker.followModel = picker.includeModel && same && picker.previous.follow_model
        }
    }
    background: Rectangle {
        color: Shell.theme.surface
        radius: Shell.theme.radiusLg
        border.color: Shell.theme.border
    }
    contentItem: ColumnLayout {
        spacing: Shell.theme.spaceSm
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true
                text: picker.phrase("open")
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                color: Shell.theme.text
            }
            FxButton {
                objectName: "wizardSpeakerImportRefresh"
                compact: true
                label: picker.phrase("refresh")
                enabled: !picker.owner.importBusy
                onActivated: picker.refresh()
            }
        }
        ListView {
            id: sources
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            model: picker.rows
            ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
            delegate: ItemDelegate {
                id: row
                required property var modelData
                property var speaker: modelData.speaker
                readonly property bool chosen: !!speaker && picker.source.project_id === modelData.project.project_id
                        && picker.source.speaker_id === speaker.speaker_id && picker.source.path === modelData.project.path
                objectName: speaker ? "wizardSource_" + modelData.project.project_id + "_" + speaker.speaker_id : ""
                width: sources.width - Shell.theme.spaceSm
                height: speaker ? Shell.theme.controlHeight : Shell.theme.controlHeightSm
                enabled: !!speaker
                hoverEnabled: !!speaker
                leftPadding: speaker ? 14 : 5
                rightPadding: 8
                onClicked: picker.owner.inspectSpeakerSource(modelData.project.project_id, modelData.project.path, speaker.speaker_id)
                background: Rectangle {
                    color: row.chosen ? Shell.theme.tint : row.hovered ? Shell.theme.surfaceAlt : "transparent"
                    radius: Shell.theme.radiusMd
                    border.color: row.visualFocus ? Shell.theme.focusRing : "transparent"
                }
                contentItem: RowLayout {
                    Text {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        color: row.speaker ? Shell.theme.text : Shell.theme.textSecondary
                        font.weight: row.speaker ? Font.Normal : Font.DemiBold
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        text: row.speaker ? row.speaker.name : row.modelData.project.name
                    }
                    Text {
                        visible: !!row.speaker
                        color: Shell.theme.textSecondary
                        textFormat: Text.PlainText
                        font.pixelSize: Shell.theme.fontCaption
                        text: row.speaker ? (row.speaker.version || picker.phrase("no_version")) + " · "
                                            + picker.phrase(row.speaker.model_configured ? "configured" : "unconfigured")
                                            + " · " + picker.phrase("card_count", {value0: row.speaker.card_count}) : ""
                    }
                }
            }
        }
        Text {
            visible: picker.owner.importBusy || !!picker.owner.importError || !picker.rows.length
            Layout.fillWidth: true
            text: picker.owner.importBusy ? picker.phrase("reading")
                    : picker.owner.importError || picker.phrase("empty")
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: picker.owner.importError ? Shell.theme.failure : Shell.theme.textSecondary
        }
        ColumnLayout {
            visible: picker.hasSource
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
            Text {
                visible: !!text
                Layout.fillWidth: true
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                text: [!picker.versionAvailable ? picker.phrase("unavailable") : "",
                       picker.source.model_error || (!picker.source.model_configured ? picker.phrase("no_model") : ""),
                       picker.source.card_error || ""].filter(Boolean).join("  ")
                color: Shell.theme.textSecondary
            }
            RowLayout {
                Layout.fillWidth: true
                Text { text: picker.phrase("reference"); color: Shell.theme.text }
                FxComboBox {
                    objectName: "wizardSourceReference"
                    Layout.fillWidth: true
                    property var cards: picker.source.cards || []
                    model: [picker.phrase("no_card")].concat(cards.map(card => card.name))
                    currentIndex: cards.findIndex(card => card.id === picker.cardId) + 1
                    label: model[currentIndex] || ""
                    accessibleName: picker.phrase("reference")
                    enabled: cards.length > 0
                    onActivated: index => picker.cardId = index > 0 ? cards[index - 1].id : ""
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Text { text: picker.phrase("include_model"); color: Shell.theme.text }
                FxSwitch {
                    objectName: "wizardSourceModel"
                    accessibleName: picker.phrase("include_model")
                    checked: picker.includeModel
                    enabled: picker.canUseModel
                    onToggled: on => { picker.includeModel = on; if (!on) picker.followModel = false }
                }
                Item { Layout.preferredWidth: Shell.theme.spaceSm }
                Text { text: picker.phrase("follow"); color: Shell.theme.text }
                FxSwitch {
                    objectName: "wizardSourceFollow"
                    accessibleName: picker.phrase("follow")
                    checked: picker.followModel
                    enabled: picker.includeModel
                    onToggled: on => picker.followModel = on
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            FxButton {
                visible: !!picker.previous.project_id
                label: picker.phrase("clear")
                onActivated: { picker.owner.clearSpeakerSource(picker.targetId); picker.close() }
            }
            Item { Layout.fillWidth: true }
            FxButton { objectName: "wizardSourceCancel"; label: I18n.text("settings.cancel"); onActivated: picker.close() }
            PrimaryButton {
                objectName: "wizardSourceApply"
                label: picker.phrase("apply")
                enabled: picker.hasSource && !picker.owner.importBusy
                onActivated: if (picker.owner.adoptSpeakerSource(picker.cardId, picker.includeModel, picker.followModel)) picker.close()
            }
        }
    }
}
