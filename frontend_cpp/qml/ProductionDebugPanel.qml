import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: panel
    property bool expanded: false
    readonly property var controller: Shell.infer
    implicitHeight: content.implicitHeight

    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    component Caption: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
    }

    ColumnLayout {
        id: content
        width: parent.width
        spacing: Shell.theme.spaceSm
        Rectangle {
            id: head
            Layout.fillWidth: true
            implicitHeight: Shell.theme.controlHeight
            radius: Shell.theme.radiusMd
            color: hover.hovered ? Shell.theme.tint : Shell.theme.surfaceAlt
            border.width: activeFocus ? 2 : 1
            border.color: activeFocus ? Shell.theme.focusRing : Shell.theme.border
            activeFocusOnTab: true
            Accessible.role: Accessible.Button
            Accessible.name: panel.tr("production.debug.title")
            Text {
                anchors.left: parent.left; anchors.leftMargin: Shell.theme.spaceMd
                anchors.right: arrow.left; anchors.rightMargin: Shell.theme.spaceSm
                anchors.verticalCenter: parent.verticalCenter
                text: panel.tr("production.debug.title")
                font.pixelSize: Shell.theme.fontBody; color: Shell.theme.text
                elide: Text.ElideRight
            }
            Text {
                id: arrow
                anchors.right: parent.right; anchors.rightMargin: Shell.theme.spaceMd
                anchors.verticalCenter: parent.verticalCenter
                text: "▸"; font.pixelSize: Shell.theme.fontBody; color: Shell.theme.textSecondary
                rotation: panel.expanded ? 90 : 0
                Behavior on rotation { NumberAnimation { duration: Shell.theme.animationsEnabled ? 360 : 0; easing.type: Easing.OutCubic } }
            }
            HoverHandler { id: hover }
            TapHandler { onTapped: panel.expanded = !panel.expanded }
            Keys.onPressed: function(event) {
                if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                    panel.expanded = !panel.expanded
                    event.accepted = true
                }
            }
        }

        ProductionReveal {
            Layout.fillWidth: true
            expanded: panel.expanded
            Rectangle {
                width: parent.width
                height: implicitHeight
                implicitHeight: fields.implicitHeight + 2 * Shell.theme.spaceMd
                color: Shell.theme.surface
                radius: Shell.theme.radiusMd
                border.color: Shell.theme.border
                ColumnLayout {
                    id: fields
                    x: Shell.theme.spaceMd; y: Shell.theme.spaceMd
                    width: parent.width - 2 * Shell.theme.spaceMd
                    spacing: Shell.theme.spaceSm
                    CurrentModelSelector { Layout.fillWidth: true }
                    RowLayout {
                        Layout.fillWidth: true
                        Caption { text: panel.tr("production.debug.reference"); color: Shell.theme.text }
                        FxButton {
                            compact: true
                            label: panel.tr("reference.manage")
                            enabled: panel.controller.hasSession
                            onActivated: panel.controller.openReferenceManager()
                        }
                    }
                    FxComboBox {
                        objectName: "productionReferenceCard"
                        Layout.fillWidth: true
                        accessibleName: panel.tr("production.debug.reference")
                        enabled: panel.controller.debugReady
                        model: panel.controller.cardNames
                        currentIndex: panel.controller.selectedCard + 1
                        label: panel.controller.cardLabel
                        onActivated: panel.controller.selectCard(index - 1)
                    }
                    Caption {
                        visible: panel.controller.hasReference
                        text: panel.controller.referenceName + " · " + panel.controller.referenceDuration
                              + " · " + panel.controller.referenceLanguage
                        color: Shell.theme.text
                    }
                    Caption {
                        text: panel.controller.referenceText || panel.tr("flow.infer.no_refs")
                        maximumLineCount: 2
                        elide: Text.ElideRight
                        HoverHandler { id: referenceHover }
                        ToolTip.visible: referenceHover.hovered && truncated
                        ToolTip.text: panel.controller.referenceText
                    }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
                    RowLayout {
                        Layout.fillWidth: true
                        Caption { text: panel.tr("flow.synth.field.speed_factor"); color: Shell.theme.text }
                        Text {
                            text: Number(panel.controller.debugSettings.speed_factor || 1).toFixed(2) + "×"
                            color: Shell.theme.accentText
                            font.pixelSize: Shell.theme.fontBody
                            font.weight: Font.DemiBold
                        }
                    }
                    Slider {
                        id: speed
                        objectName: "productionSpeed"
                        Layout.fillWidth: true
                        enabled: panel.controller.debugReady
                        from: 0.50; to: 3.00; stepSize: 0.05
                        snapMode: Slider.SnapAlways
                        wheelEnabled: false
                        value: Number(panel.controller.debugSettings.speed_factor || 1)
                        Accessible.name: panel.tr("flow.synth.field.speed_factor")
                        onMoved: panel.controller.setDebugSetting("speed_factor", Number(value.toFixed(2)))
                        background: Rectangle {
                            x: speed.leftPadding; y: speed.topPadding + speed.availableHeight / 2 - height / 2
                            width: speed.availableWidth; implicitHeight: 4; height: implicitHeight
                            radius: 2; color: Shell.theme.border
                            Rectangle { width: speed.visualPosition * parent.width; height: parent.height; radius: 2; color: Shell.theme.accent }
                        }
                        handle: Rectangle {
                            x: speed.leftPadding + speed.visualPosition * (speed.availableWidth - width)
                            y: speed.topPadding + speed.availableHeight / 2 - height / 2
                            implicitWidth: 18; implicitHeight: 18; radius: 9
                            color: speed.pressed ? Shell.theme.tint : Shell.theme.surface
                            border.color: speed.activeFocus ? Shell.theme.focusRing : Shell.theme.accent
                            border.width: 2
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Caption { text: "0.50×" }
                        Caption { text: "3.00×"; horizontalAlignment: Text.AlignRight }
                    }
                    GridLayout {
                        Layout.fillWidth: true
                        columns: width < 340 ? 1 : 3
                        columnSpacing: Shell.theme.spaceSm
                        rowSpacing: Shell.theme.spaceSm
                        enabled: panel.controller.debugReady
                        Repeater {
                            model: ["top_k", "top_p", "temperature"]
                            delegate: ColumnLayout {
                                id: parameter
                                required property string modelData
                                Layout.fillWidth: true; Layout.preferredWidth: 1
                                spacing: 4
                                Caption { text: panel.tr("flow.synth.field." + parameter.modelData) }
                                FxTextField {
                                    id: numeric
                                    Layout.fillWidth: true
                                    inputMethodHints: Qt.ImhFormattedNumbersOnly
                                    Accessible.name: panel.tr("flow.synth.field." + parameter.modelData)
                                    Binding on text {
                                        value: panel.controller.debugSettings[parameter.modelData] === undefined
                                               ? "" : String(panel.controller.debugSettings[parameter.modelData])
                                        when: !numeric.activeFocus
                                        restoreMode: Binding.RestoreNone
                                    }
                                    onTextEdited: panel.controller.setDebugSetting(parameter.modelData, text)
                                }
                            }
                        }
                    }
                    GridLayout {
                        Layout.fillWidth: true
                        columns: width < 340 ? 1 : 2
                        columnSpacing: Shell.theme.spaceSm
                        rowSpacing: Shell.theme.spaceSm
                        enabled: panel.controller.debugReady
                        ColumnLayout {
                            Layout.fillWidth: true; Layout.preferredWidth: 1; spacing: 4
                            Caption { text: panel.tr("flow.synth.field.text_lang") }
                            FxComboBox {
                                objectName: "productionInferenceLanguage"
                                Layout.fillWidth: true
                                model: panel.controller.languageChoices
                                currentIndex: panel.controller.languageValues.indexOf(panel.controller.debugSettings.text_lang)
                                label: model[currentIndex] || ""
                                accessibleName: panel.tr("flow.synth.field.text_lang")
                                onActivated: panel.controller.setDebugSetting("text_lang", panel.controller.languageValues[index])
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; Layout.preferredWidth: 1; spacing: 4
                            Caption { text: panel.tr("production.debug.split") }
                            FxComboBox {
                                Layout.fillWidth: true
                                model: panel.controller.splitChoices
                                currentIndex: panel.controller.splitValues.indexOf(panel.controller.debugSettings.text_split_method)
                                label: model[currentIndex] || ""
                                accessibleName: panel.tr("production.debug.split")
                                onActivated: panel.controller.setDebugSetting("text_split_method", panel.controller.splitValues[index])
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; Layout.preferredWidth: 1; spacing: 4
                            visible: panel.controller.sampleStepChoices.length > 0
                            Caption { text: panel.tr("flow.synth.field.sample_steps") }
                            FxComboBox {
                                Layout.fillWidth: true
                                model: panel.controller.sampleStepChoices
                                currentIndex: model.indexOf(Number(panel.controller.debugSettings.sample_steps))
                                label: currentIndex >= 0 ? String(model[currentIndex]) : String(panel.controller.debugSettings.sample_steps || "")
                                accessibleName: panel.tr("flow.synth.field.sample_steps")
                                onActivated: panel.controller.setDebugSetting("sample_steps", model[index])
                            }
                        }
                    }
                    Caption { text: panel.controller.modelLabel; visible: text !== "" }
                    Caption { text: panel.tr("production.debug.hint") }
                    Caption {
                        visible: text !== ""
                        text: panel.controller.synthesisErrorLabel || panel.controller.errorLabel
                        color: Shell.theme.danger
                    }
                }
            }
        }
    }
}
