pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: page
    required property var controller

    component Caption: Text {
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }

    Popup {
        id: picker
        objectName: "lyricsPresetPicker"
        visible: page.controller.lyricsPickerVisible
        anchors.centerIn: Overlay.overlay
        width: Math.min(620, page.width - 24)
        height: Math.min(560, page.height - 24)
        padding: Shell.theme.spaceLg
        modal: true
        focus: true
        closePolicy: page.controller.lyricsBusy ? Popup.NoAutoClose : Popup.CloseOnEscape
        onOpened: presetList.forceActiveFocus()
        onClosed: if (page.controller.lyricsPickerVisible && !page.controller.lyricsBusy)
                      page.controller.cancelLyricsPicker()
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.color: Shell.theme.borderStrong
        }

        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            RowLayout {
                Layout.fillWidth: true
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Shell.theme.spaceXs
                    Text {
                        Layout.fillWidth: true
                        text: I18n.text("lyrics.selection.open")
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontSubtitle
                        font.weight: Font.DemiBold
                        wrapMode: Text.Wrap
                    }
                    Caption {
                        Layout.fillWidth: true
                        text: I18n.text("lyrics.selection.choose_hint")
                    }
                }
                ToolButton {
                    id: closePicker
                    objectName: "lyricsPickerClose"
                    text: "×"
                    Accessible.name: I18n.text("lyrics.selection.close")
                    enabled: !page.controller.lyricsBusy
                    onClicked: page.controller.cancelLyricsPicker()
                    contentItem: Text {
                        text: closePicker.text
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontSubtitle
                        horizontalAlignment: Text.AlignHCenter
                        verticalAlignment: Text.AlignVCenter
                    }
                    background: Rectangle {
                        radius: Shell.theme.radiusSm
                        color: closePicker.hovered ? Shell.theme.hover : "transparent"
                        border.color: closePicker.activeFocus ? Shell.theme.focusRing : "transparent"
                    }
                }
            }
            Caption {
                Layout.fillWidth: true
                text: page.controller.projectLabel + " / "
                      + I18n.text("category." + page.controller.category)
                      + (page.controller.category === "air"
                         ? " / " + I18n.text("air.language." + page.controller.language) : "")
                font.weight: Font.DemiBold
            }
            Caption {
                Layout.fillWidth: true
                objectName: "lyricsPickerCurrent"
                text: I18n.text("lyrics.selection.current") + " · "
                      + (page.controller.lyricsCurrent.builtin
                         ? I18n.text("lyrics.selection.builtin")
                         : page.controller.lyricsCurrent.name || I18n.text("lyrics.selection.project_saved"))
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }

            GridLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                columns: picker.width < 420 ? 1 : 2
                columnSpacing: Shell.theme.spaceMd
                rowSpacing: Shell.theme.spaceSm
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.preferredWidth: 1
                    Caption {
                        Layout.fillWidth: true
                        text: I18n.text("lyrics.selection.saved_count", {count: page.controller.lyricsPickerRows.length})
                        font.weight: Font.DemiBold
                    }
                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: 70
                        ListView {
                            id: presetList
                            objectName: "lyricsPickerList"
                            anchors.fill: parent
                            clip: true
                            spacing: 6
                            model: page.controller.lyricsPickerRows
                            enabled: !page.controller.lyricsBusy
                            activeFocusOnTab: true
                            keyNavigationEnabled: false
                            Keys.onDownPressed: {
                                incrementCurrentIndex()
                                if (currentIndex >= 0) page.controller.selectLyricsPreset(page.controller.lyricsPickerRows[currentIndex].id)
                            }
                            Keys.onUpPressed: {
                                decrementCurrentIndex()
                                if (currentIndex >= 0) page.controller.selectLyricsPreset(page.controller.lyricsPickerRows[currentIndex].id)
                            }
                            ScrollBar.vertical: VScrollBar { compact: true }
                            delegate: Button {
                                id: entry
                                required property var modelData
                                required property int index
                                readonly property string presetId: modelData.id
                                readonly property bool selected: presetId === page.controller.lyricsPickerSelectedId
                                objectName: "lyricsPickerEntry_" + index
                                width: presetList.width - 10
                                implicitHeight: entryBody.implicitHeight + 18
                                padding: 9
                                activeFocusOnTab: true
                                Accessible.name: modelData.name
                                Accessible.role: Accessible.RadioButton
                                Accessible.checked: selected
                                onClicked: {
                                    presetList.currentIndex = index
                                    page.controller.selectLyricsPreset(presetId)
                                }
                                background: Rectangle {
                                    radius: Shell.theme.radiusSm
                                    color: entry.selected ? Shell.theme.tint
                                          : entry.hovered ? Shell.theme.hover : Shell.theme.surface
                                    border.color: entry.activeFocus ? Shell.theme.focusRing
                                                  : entry.selected ? Shell.theme.accent : Shell.theme.borderStrong
                                    border.width: entry.activeFocus ? 2 : 1
                                }
                                contentItem: RowLayout {
                                    id: entryBody
                                    spacing: 8
                                    Rectangle {
                                        Layout.alignment: Qt.AlignTop
                                        Layout.topMargin: 3
                                        implicitWidth: 14
                                        implicitHeight: 14
                                        radius: 7
                                        color: Shell.theme.surface
                                        border.color: entry.selected ? Shell.theme.accentText : Shell.theme.borderStrong
                                        border.width: entry.selected ? 4 : 1
                                    }
                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 4
                                        Text {
                                            Layout.fillWidth: true
                                            text: entry.modelData.name
                                            color: Shell.theme.text
                                            font.pixelSize: Shell.theme.fontCaption
                                            font.weight: Font.DemiBold
                                            textFormat: Text.PlainText
                                            wrapMode: Text.WrapAnywhere
                                        }
                                        Flow {
                                            Layout.fillWidth: true
                                            spacing: 4
                                            Rectangle {
                                                visible: entry.presetId === page.controller.lyricsCurrent.id
                                                width: currentBadge.implicitWidth + 8
                                                height: currentBadge.implicitHeight + 4
                                                radius: 4
                                                color: Shell.theme.surfaceAlt
                                                Caption {
                                                    id: currentBadge
                                                    anchors.centerIn: parent
                                                    text: I18n.text("lyrics.selection.current_badge")
                                                }
                                            }
                                            Rectangle {
                                                visible: entry.presetId === page.controller.lyricsPickerRememberedId
                                                width: defaultBadge.implicitWidth + 8
                                                height: defaultBadge.implicitHeight + 4
                                                radius: 4
                                                color: Shell.theme.tint
                                                Caption {
                                                    id: defaultBadge
                                                    anchors.centerIn: parent
                                                    text: I18n.text("lyrics.selection.default_badge")
                                                    color: Shell.theme.accentText
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        Caption {
                            anchors.fill: parent
                            anchors.margins: 7
                            visible: presetList.count === 0
                            text: I18n.text(page.controller.lyricsPickerLoading
                                            ? "lyrics.selection.loading" : "lyrics.selection.empty")
                        }
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.preferredWidth: 1
                    Caption {
                        Layout.fillWidth: true
                        text: I18n.text("lyrics.selection.preview")
                        font.weight: Font.DemiBold
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: 90
                        color: Shell.theme.surfaceAlt
                        border.color: Shell.theme.border
                        radius: Shell.theme.radiusSm
                        ColumnLayout {
                            anchors.fill: parent
                            anchors.margins: 10
                            spacing: 6
                            Text {
                                Layout.fillWidth: true
                                text: page.controller.lyricsPickerSelectedName
                                visible: text.length > 0
                                textFormat: Text.PlainText
                                color: Shell.theme.text
                                font.weight: Font.DemiBold
                                font.pixelSize: Shell.theme.fontCaption
                                wrapMode: Text.WrapAnywhere
                            }
                            Caption {
                                Layout.fillWidth: true
                                visible: page.controller.lyricsPickerLoading || !page.controller.lyricsPickerSelectedId
                                text: I18n.text(page.controller.lyricsPickerLoading
                                                ? "lyrics.selection.loading" : "lyrics.selection.preview_hint")
                            }
                            ListView {
                                id: previewList
                                objectName: "lyricsPickerPreview"
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                model: page.controller.lyricsPickerPreview
                                clip: true
                                spacing: 6
                                ScrollBar.vertical: VScrollBar { compact: true }
                                delegate: ColumnLayout {
                                    id: previewRow
                                    required property var modelData
                                    width: previewList.width - 10
                                    spacing: 4
                                    Caption {
                                        Layout.fillWidth: true
                                        text: previewRow.modelData.filename
                                        wrapMode: Text.WrapAnywhere
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: previewRow.modelData.text || I18n.text("lyrics.selection.blank")
                                        color: previewRow.modelData.text ? Shell.theme.text : Shell.theme.textSecondary
                                        font.pixelSize: Shell.theme.fontCaption
                                        textFormat: Text.PlainText
                                        wrapMode: Text.WrapAnywhere
                                    }
                                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
                                }
                            }
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                implicitHeight: rememberBody.implicitHeight + 20
                radius: Shell.theme.radiusSm
                color: Shell.theme.surfaceAlt
                border.color: Shell.theme.border
                ColumnLayout {
                    id: rememberBody
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 10
                    spacing: 4
                    CheckBox {
                        id: remember
                        objectName: "lyricsPickerRemember"
                        Layout.fillWidth: true
                        text: I18n.text("lyrics.selection.remember")
                        checked: page.controller.lyricsPickerRemember
                        enabled: !!page.controller.lyricsPickerSelectedId && !page.controller.lyricsBusy
                        onToggled: page.controller.setLyricsPickerRemember(checked)
                        Keys.onReturnPressed: if (openPreset.enabled) page.controller.openSelectedLyricsPreset()
                        padding: 0
                        spacing: 8
                        indicator: Rectangle {
                            implicitWidth: 16
                            implicitHeight: 16
                            y: (remember.height - height) / 2
                            radius: 3
                            color: remember.checked ? Shell.theme.accent : Shell.theme.surface
                            border.color: remember.activeFocus ? Shell.theme.focusRing : Shell.theme.borderStrong
                            border.width: remember.activeFocus ? 2 : 1
                            Text {
                                anchors.centerIn: parent
                                text: "✓"
                                visible: remember.checked
                                color: Shell.theme.onAccent
                                font.pixelSize: 12
                            }
                        }
                        contentItem: Text {
                            leftPadding: remember.indicator.width + remember.spacing
                            text: remember.text
                            font.pixelSize: Shell.theme.fontCaption
                            font.weight: Font.DemiBold
                            color: remember.enabled ? Shell.theme.text : Shell.theme.textDisabled
                            wrapMode: Text.Wrap
                        }
                    }
                    Caption {
                        Layout.fillWidth: true
                        Layout.leftMargin: 24
                        text: I18n.text("lyrics.selection.remember_hint")
                    }
                }
            }
            Text {
                objectName: "lyricsPickerError"
                Layout.fillWidth: true
                text: page.controller.lyricsPickerError
                visible: text.length > 0
                color: Shell.theme.failure
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                spacing: Shell.theme.spaceSm
                FxButton {
                    objectName: "lyricsPickerCancel"
                    label: I18n.text("land.lyrics.cancel")
                    enabled: !page.controller.lyricsBusy
                    onActivated: page.controller.cancelLyricsPicker()
                }
                PrimaryButton {
                    id: openPreset
                    objectName: "lyricsPickerOpen"
                    label: I18n.text("lyrics.selection.apply")
                    enabled: !!page.controller.lyricsPickerSelectedId && !page.controller.lyricsPickerLoading
                             && !page.controller.lyricsBusy && !page.controller.lyricsPickerError
                    onActivated: page.controller.openSelectedLyricsPreset()
                }
            }
        }
    }

    Popup {
        id: confirm
        objectName: "lyricsPresetSwitchConfirm"
        visible: page.controller.lyricsSwitchConfirmVisible
        anchors.centerIn: Overlay.overlay
        width: Math.min(440, page.width - 24)
        padding: Shell.theme.spaceLg
        modal: true
        focus: true
        closePolicy: page.controller.lyricsBusy ? Popup.NoAutoClose : Popup.CloseOnEscape
        onOpened: cancelSwitch.forceActiveFocus()
        onClosed: if (page.controller.lyricsSwitchConfirmVisible && !page.controller.lyricsBusy)
                      page.controller.cancelLyricsSwitch()
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.color: Shell.theme.borderStrong
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            Text {
                Layout.fillWidth: true
                text: I18n.text(page.controller.lyricsRestorePending
                                ? "lyrics.selection.restore_title" : "lyrics.selection.discard_title")
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
            }
            Caption {
                Layout.fillWidth: true
                font.pixelSize: Shell.theme.fontCaption
                text: I18n.text(page.controller.lyricsRestorePending
                                ? "lyrics.selection.restore_hint" : "lyrics.selection.discard_hint")
            }
            Caption {
                Layout.fillWidth: true
                font.pixelSize: Shell.theme.fontCaption
                visible: page.controller.lyricsRestorePending && page.controller.hasUnsavedText
                text: I18n.text("lyrics.selection.restore_dirty")
                color: Shell.theme.warning
            }
            Text {
                Layout.fillWidth: true
                text: page.controller.lyricsPickerError
                visible: text.length > 0
                color: Shell.theme.failure
                font.pixelSize: Shell.theme.fontCaption
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                spacing: Shell.theme.spaceSm
                FxButton {
                    id: cancelSwitch
                    objectName: "lyricsSwitchCancel"
                    label: I18n.text("land.lyrics.cancel")
                    enabled: !page.controller.lyricsBusy
                    onActivated: page.controller.cancelLyricsSwitch()
                }
                PrimaryButton {
                    objectName: "lyricsSwitchAccept"
                    label: I18n.text(page.controller.lyricsRestorePending
                                    ? "lyrics.selection.restore" : "lyrics.selection.discard_apply")
                    enabled: !page.controller.lyricsBusy
                    onActivated: page.controller.confirmLyricsSwitch()
                }
            }
        }
    }
}
