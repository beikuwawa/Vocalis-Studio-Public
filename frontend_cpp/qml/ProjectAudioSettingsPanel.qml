// Persistent controls over the project's one export_settings authority.
// This panel only reads/saves preferences; it never prepares or alters an audio track.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import Vocalis 1.0

Item {
    id: panel
    property var controller: Shell.audioSettings
    property bool processingOpen: false
    property bool exportOpen: false
    property bool combinedExport: false
    property bool productionMotion: false
    property bool toolsDialog: false
    property string directoryError: ""
    readonly property bool editable: !!controller && controller.loaded && !controller.loading
    implicitHeight: content.implicitHeight

    function tr(key) {
        return I18n.language !== "" ? I18n.text(key) : ""
    }

    component FieldLabel: Text {
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.Wrap
        Layout.fillWidth: true
    }

    component FieldError: Text {
        textFormat: Text.PlainText
        color: Shell.theme.danger
        font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.Wrap
        visible: text !== ""
        Layout.fillWidth: true
    }

    component SectionHead: Rectangle {
        id: head
        property string label: ""
        property bool expanded: false
        signal activated()
        implicitHeight: Shell.theme.controlHeight
        radius: Shell.theme.radiusMd
        color: hover.hovered ? Shell.theme.tint : Shell.theme.surfaceAlt
        border.width: activeFocus ? 2 : 1
        border.color: activeFocus ? Shell.theme.focusRing : Shell.theme.border
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: label
        Text {
            anchors.left: parent.left
            anchors.leftMargin: Shell.theme.spaceMd
            anchors.right: arrow.left
            anchors.rightMargin: Shell.theme.spaceSm
            anchors.verticalCenter: parent.verticalCenter
            text: head.label
            textFormat: Text.PlainText
            font.pixelSize: Shell.theme.fontBody
            color: Shell.theme.text
            elide: Text.ElideRight
        }
        Text {
            id: arrow
            anchors.right: parent.right
            anchors.rightMargin: Shell.theme.spaceMd
            anchors.verticalCenter: parent.verticalCenter
            text: "▸"
            font.pixelSize: Shell.theme.fontBody
            color: Shell.theme.textSecondary
            rotation: head.expanded ? 90 : 0
            Behavior on rotation { NumberAnimation { duration: panel.productionMotion && Shell.theme.animationsEnabled ? 360 : 0; easing.type: Easing.OutCubic } }
        }
        HoverHandler { id: hover }
        TapHandler { onTapped: head.activated() }
        Keys.onPressed: function(event) {
            if (event.key === Qt.Key_Space || event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                head.activated()
                event.accepted = true
            }
        }
    }

    Connections {
        target: panel.controller
        function onChanged() { panel.directoryError = "" }
    }

    FolderDialog {
        id: folderDialog
        property string projectId: ""
        property string projectPath: ""
        title: panel.tr("project.audio_settings.directory")
        currentFolder: Shell.urlForPath(panel.controller ? panel.controller.exportRoot : "")
        onAccepted: {
            panel.directoryError = ""
            if (panel.controller && projectId === Shell.client.openedProjectId
                    && projectPath === Shell.client.openedPath)
                panel.controller.setExportRoot(Shell.localPath(selectedFolder))
        }
    }

    ColumnLayout {
        id: content
        width: parent.width
        spacing: Shell.theme.spaceSm

        GridLayout {
            Layout.fillWidth: true
            visible: !panel.toolsDialog
            columns: panel.combinedExport || panel.width < 560 ? 1 : 2
            columnSpacing: Shell.theme.spaceSm
            rowSpacing: Shell.theme.spaceSm
            SectionHead {
                Layout.fillWidth: true
                label: panel.controller && panel.controller.loaded
                       ? panel.controller.processingSummary
                       : panel.tr("project.audio_settings.processing_title")
                expanded: panel.processingOpen
                onActivated: panel.processingOpen = !panel.processingOpen
                ToolTip.visible: hoveredProcessing.hovered
                ToolTip.text: panel.tr("project.audio_settings.processing_help")
                HoverHandler { id: hoveredProcessing }
            }
            SectionHead {
                Layout.fillWidth: true
                visible: !panel.combinedExport
                label: panel.controller ? panel.controller.exportSummary : ""
                expanded: panel.exportOpen
                onActivated: panel.exportOpen = !panel.exportOpen
            }
        }

        ProductionReveal {
            Layout.fillWidth: true
            expanded: panel.processingOpen && panel.editable
            animated: panel.productionMotion
            Rectangle {
                width: parent.width
                height: implicitHeight
                implicitHeight: processingFields.implicitHeight + 2 * Shell.theme.spaceMd
                radius: Shell.theme.radiusMd
                color: Shell.theme.surface
                border.width: 1
                border.color: Shell.theme.border
                ColumnLayout {
                    id: processingFields
                    x: Shell.theme.spaceMd
                    y: Shell.theme.spaceMd
                    width: parent.width - 2 * Shell.theme.spaceMd
                    spacing: Shell.theme.spaceSm
                    FieldLabel {
                        visible: panel.combinedExport && !panel.toolsDialog
                        text: panel.tr("project.audio_settings.processing_group")
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontBody
                        font.weight: Font.DemiBold
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        FieldLabel {
                            text: panel.tr("project.audio_settings.loudness")
                            color: Shell.theme.text
                        }
                        FxSwitch {
                            checked: panel.controller ? panel.controller.loudnessEnabled : false
                            accessibleName: panel.tr("project.audio_settings.loudness")
                            onToggled: function(on) { panel.controller.setLoudnessEnabled(on) }
                        }
                    }
                    GridLayout {
                        Layout.fillWidth: true
                        columns: panel.combinedExport
                                 ? (width >= 3 * (numericMetrics.advanceWidth("-70.0") + targetInput.leftPadding + targetInput.rightPadding)
                                    + 2 * columnSpacing ? 3 : 1)
                                 : (width < 460 ? 1 : 3)
                        columnSpacing: Shell.theme.spaceMd
                        rowSpacing: Shell.theme.spaceSm
                        enabled: panel.controller ? panel.controller.loudnessEnabled : false
                        FontMetrics { id: numericMetrics; font: targetInput.font }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 4
                            FieldLabel { text: panel.tr("project.audio_settings.target") + " · LUFS" }
                            FxTextField {
                                id: targetInput
                                Layout.fillWidth: true
                                inputMethodHints: Qt.ImhFormattedNumbersOnly
                                Accessible.name: panel.tr("project.audio_settings.target")
                                // Text fields cannot change value on a page wheel event.
                                validator: DoubleValidator { bottom: -70; top: -5; decimals: 1; notation: DoubleValidator.StandardNotation; locale: "C" }
                                Binding on text {
                                    value: panel.controller ? panel.controller.targetLufsText : ""
                                    when: !targetInput.activeFocus
                                    restoreMode: Binding.RestoreNone
                                }
                                onTextEdited: panel.controller.setTargetLufsText(text)
                            }
                            FieldError { text: panel.controller ? panel.controller.targetError : "" }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 4
                            FieldLabel { text: panel.tr("project.audio_settings.tolerance") + " · LU" }
                            FxTextField {
                                id: toleranceInput
                                Layout.fillWidth: true
                                inputMethodHints: Qt.ImhFormattedNumbersOnly
                                Accessible.name: panel.tr("project.audio_settings.tolerance")
                                validator: DoubleValidator { bottom: 0.01; top: 5; decimals: 2; notation: DoubleValidator.StandardNotation; locale: "C" }
                                Binding on text {
                                    value: panel.controller ? panel.controller.toleranceText : ""
                                    when: !toleranceInput.activeFocus
                                    restoreMode: Binding.RestoreNone
                                }
                                onTextEdited: panel.controller.setToleranceText(text)
                            }
                            FieldError { text: panel.controller ? panel.controller.toleranceError : "" }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 4
                            FieldLabel { text: panel.tr("project.audio_settings.peak") + " · dBTP" }
                            FxTextField {
                                id: peakInput
                                Layout.fillWidth: true
                                inputMethodHints: Qt.ImhFormattedNumbersOnly
                                Accessible.name: panel.tr("project.audio_settings.peak")
                                validator: DoubleValidator { bottom: -9; top: 0; decimals: 1; notation: DoubleValidator.StandardNotation; locale: "C" }
                                Binding on text {
                                    value: panel.controller ? panel.controller.peakText : ""
                                    when: !peakInput.activeFocus
                                    restoreMode: Binding.RestoreNone
                                }
                                onTextEdited: panel.controller.setPeakText(text)
                            }
                            FieldError { text: panel.controller ? panel.controller.peakError : "" }
                        }
                    }
                    FieldLabel { visible: !panel.toolsDialog; text: panel.tr("project.audio_settings.processing_hint") }
                }
            }

        }
        ProductionReveal {
            Layout.fillWidth: true
            expanded: (panel.combinedExport ? panel.processingOpen : panel.exportOpen) && panel.editable
            animated: panel.productionMotion
            Rectangle {
                width: parent.width
                height: implicitHeight
                implicitHeight: exportFields.implicitHeight + 2 * Shell.theme.spaceMd
                radius: Shell.theme.radiusMd
                color: Shell.theme.surface
                border.width: 1
                border.color: Shell.theme.border
                ColumnLayout {
                    id: exportFields
                    x: Shell.theme.spaceMd
                    y: Shell.theme.spaceMd
                    width: parent.width - 2 * Shell.theme.spaceMd
                    spacing: Shell.theme.spaceSm
                    FieldLabel {
                        visible: panel.combinedExport
                        text: panel.tr("project.audio_settings.export_group")
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontBody
                        font.weight: Font.DemiBold
                    }
                    GridLayout {
                        Layout.fillWidth: true
                        columns: width < 460 ? 1 : 3
                        columnSpacing: Shell.theme.spaceMd
                        rowSpacing: Shell.theme.spaceSm
                        ColumnLayout {
                            Layout.fillWidth: true
                            FieldLabel { text: panel.tr("project.audio_settings.format") }
                            FxComboBox {
                                Layout.fillWidth: true
                                model: panel.controller ? panel.controller.formatOptions : []
                                currentIndex: panel.controller ? panel.controller.formatIndex : -1
                                label: currentIndex >= 0 ? model[currentIndex] : ""
                                accessibleName: panel.tr("project.audio_settings.format")
                                onActivated: function(index) { panel.controller.setFormatIndex(index) }
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            FieldLabel { text: panel.tr("project.audio_settings.rate") }
                            FxComboBox {
                                Layout.fillWidth: true
                                model: panel.controller ? panel.controller.rateOptions : []
                                currentIndex: panel.controller ? panel.controller.rateIndex : -1
                                label: currentIndex >= 0 ? model[currentIndex] : ""
                                accessibleName: panel.tr("project.audio_settings.rate")
                                onActivated: function(index) { panel.controller.setRateIndex(index) }
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            FieldLabel { text: panel.tr("project.audio_settings.channels") }
                            FxComboBox {
                                Layout.fillWidth: true
                                model: panel.controller ? panel.controller.channelOptions : []
                                currentIndex: panel.controller ? panel.controller.channelIndex : -1
                                label: currentIndex >= 0 ? model[currentIndex] : ""
                                accessibleName: panel.tr("project.audio_settings.channels")
                                onActivated: function(index) { panel.controller.setChannelIndex(index) }
                            }
                        }
                    }
                    FieldLabel { text: panel.tr("project.audio_settings.directory") }
                    TextEdit {
                        Layout.fillWidth: true
                        Layout.preferredHeight: contentHeight
                        text: panel.controller ? panel.controller.exportRoot : ""
                        textFormat: TextEdit.PlainText
                        readOnly: true
                        selectByMouse: true
                        wrapMode: TextEdit.Wrap
                        font.pixelSize: Shell.theme.fontBody
                        color: Shell.theme.text
                        Accessible.name: panel.tr("project.audio_settings.directory")
                    }
                    FieldError { text: panel.controller ? panel.controller.rootError : "" }
                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: implicitHeight
                        spacing: Shell.theme.spaceSm
                        FxButton {
                            label: panel.tr("project.audio_settings.open_directory")
                            enabled: panel.editable && !panel.controller.dirty && !panel.controller.saving
                                     && panel.controller.exportRoot !== ""
                            onActivated: {
                                panel.directoryError = ""
                                if (!Shell.openLocalPath(panel.controller.exportRoot)) panel.directoryError = Shell.openPathError
                            }
                        }
                        FxButton {
                            label: panel.tr("project.audio_settings.change")
                            onActivated: {
                                folderDialog.projectId = Shell.client.openedProjectId
                                folderDialog.projectPath = Shell.client.openedPath
                                folderDialog.open()
                            }
                        }
                    }
                    FieldError { text: panel.directoryError }
                }
            }

        }
        FieldLabel {
            visible: panel.processingOpen || (!panel.combinedExport && panel.exportOpen)
                     || !panel.controller || !panel.controller.loaded
            text: panel.controller ? panel.controller.statusText : panel.tr("project.audio_settings.no_project")
        }
        FieldError { text: panel.controller ? panel.controller.errorLabel : "" }
        FieldLabel {
            visible: text !== ""
            text: panel.controller ? panel.controller.errorDetail : ""
        }
        Flow {
            Layout.fillWidth: true
            Layout.preferredHeight: implicitHeight
            spacing: Shell.theme.spaceSm
            visible: !!panel.controller && panel.controller.errorLabel !== ""
            FxButton {
                label: panel.tr("settings.retry")
                enabled: !!panel.controller && panel.controller.hasProject
                         && !panel.controller.loading && !panel.controller.saving
                onActivated: {
                    if (panel.controller.loaded && panel.controller.dirty) panel.controller.saveNow()
                    else panel.controller.reload()
                }
            }
            FxButton {
                label: panel.tr("project.audio_settings.revert_reload")
                visible: !!panel.controller && panel.controller.loaded && panel.controller.dirty
                enabled: visible && !panel.controller.loading && !panel.controller.saving
                onActivated: panel.controller.revertAndReload()
            }
        }
    }
}
