// Prepare-only view over Shell.manual. The owner opens/closes this one Popup;
// processing, confirmation and current-track refresh remain in existing controllers.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Popup {
    id: dialog
    objectName: "preparationRemedyDialog"
    readonly property var manual: Shell.manual
    readonly property bool editable: manual.preparationContext && manual.prepareMode
                                     && manual.selected >= 0 && manual.selectedRemediable && !manual.busy
    readonly property int selectedIndex: manual.selected
    property bool detailsOpen: false

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(850, Math.max(340, (parent ? parent.width : 882) - 32))
    height: Math.min(570, Math.max(300, (parent ? parent.height : 602) - 32))
    modal: true
    dim: true
    focus: true
    padding: 18
    closePolicy: Popup.NoAutoClose

    function text(key) { return I18n.language !== "" ? I18n.text(key) : "" }
    function closeOrCancel() {
        if (manual.busy) manual.cancel()
        else dialog.close()
    }

    onOpened: closeButton.forceActiveFocus()
    onClosed: {
        limiterConfirm.close()
        exceptionConfirm.close()
        detailsOpen = false
        manual.player.stop()
        manual.dismissPreparation()
    }
    onSelectedIndexChanged: {
        limiterConfirm.close()
        exceptionConfirm.close()
    }

    background: Rectangle {
        color: Shell.theme.surface
        radius: Shell.theme.radiusLg
        border.width: 1
        border.color: Shell.theme.border
    }

    contentItem: FocusScope {
        Keys.onEscapePressed: function(event) { dialog.closeOrCancel(); event.accepted = true }
        ColumnLayout {
            anchors.fill: parent
            spacing: 10
            Text {
                Layout.fillWidth: true
                text: dialog.text("preparation.remedy.title")
                color: Shell.theme.text
                font.pixelSize: 18
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
            }
            Text {
                Layout.fillWidth: true
                text: dialog.text("preparation.remedy.hint")
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.Wrap
            }

            ScrollView {
                id: bodyScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 0
                Layout.preferredHeight: 0
                clip: true
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                ColumnLayout {
                    width: Math.max(0, bodyScroll.availableWidth - 10)
                    spacing: 10

                    Rectangle {
                        id: failureTable
                        Layout.fillWidth: true
                        Layout.preferredHeight: 32 + Math.max(48, Math.min(154, dialog.manual.items.count * 44))
                        color: Shell.theme.surface
                        border.width: 1
                        border.color: Shell.theme.border
                        radius: Shell.theme.radiusSm
                        readonly property real innerWidth: Math.max(0, width - 12)
                        readonly property real nameWidth: innerWidth * 0.23
                        readonly property real textWidth: innerWidth * 0.29
                        readonly property real durationWidth: innerWidth * 0.13
                        readonly property real reasonWidth: innerWidth - nameWidth - textWidth - durationWidth
                        ColumnLayout {
                            anchors.fill: parent
                            anchors.margins: 1
                            spacing: 0
                            Rectangle {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 30
                                color: Shell.theme.surfaceAlt
                                Row {
                                    height: parent.height
                                    Text { width: failureTable.nameWidth; height: parent.height; leftPadding: 7; text: dialog.text("preparation.remedy.filename"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight }
                                    Text { width: failureTable.textWidth; height: parent.height; leftPadding: 5; text: dialog.text("preparation.remedy.text"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight }
                                    Text { width: failureTable.durationWidth; height: parent.height; leftPadding: 5; text: dialog.text("preparation.remedy.duration"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight }
                                    Text { width: failureTable.reasonWidth; height: parent.height; leftPadding: 5; text: dialog.text("preparation.remedy.reason"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight }
                                }
                            }
                            ListView {
                                id: failures
                                objectName: "preparationFailures"
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                model: dialog.manual.items
                                clip: true
                                enabled: !dialog.manual.busy
                                boundsBehavior: Flickable.StopAtBounds
                                ScrollBar.vertical: VScrollBar { compact: true; policy: ScrollBar.AsNeeded }
                                delegate: Rectangle {
                                    id: failureRow
                                    required property int index
                                    required property string filenameLabel
                                    required property string textLabel
                                    required property string durationLabel
                                    required property string errorLabel
                                    width: failureTable.innerWidth
                                    height: 44
                                    color: index === dialog.manual.selected ? Shell.theme.tint
                                           : rowHover.hovered ? Shell.theme.surfaceAlt : Shell.theme.surface
                                    activeFocusOnTab: true
                                    Accessible.role: Accessible.ListItem
                                    Accessible.name: filenameLabel
                                    Row {
                                        height: parent.height
                                        Text { width: failureTable.nameWidth; height: parent.height; leftPadding: 7; rightPadding: 5; text: failureRow.filenameLabel; textFormat: Text.PlainText; color: Shell.theme.text; font.pixelSize: Shell.theme.fontMicro; verticalAlignment: Text.AlignVCenter; elide: Text.ElideMiddle }
                                        Text { width: failureTable.textWidth; height: parent.height; leftPadding: 5; rightPadding: 5; text: failureRow.textLabel; textFormat: Text.PlainText; color: Shell.theme.text; font.pixelSize: Shell.theme.fontMicro; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight }
                                        Text { width: failureTable.durationWidth; height: parent.height; leftPadding: 5; rightPadding: 3; text: failureRow.durationLabel; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight }
                                        Text { width: failureTable.reasonWidth; height: parent.height; leftPadding: 5; rightPadding: 5; text: failureRow.errorLabel; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight }
                                    }
                                    HoverHandler { id: rowHover }
                                    ToolTip.visible: rowHover.hovered
                                    ToolTip.text: filenameLabel + "\n" + textLabel + "\n" + durationLabel + "\n" + errorLabel
                                    Keys.onPressed: function(event) {
                                        if (event.key === Qt.Key_Return || event.key === Qt.Key_Space) {
                                            dialog.manual.select(index)
                                            event.accepted = true
                                        }
                                    }
                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: { failureRow.forceActiveFocus(); dialog.manual.select(failureRow.index) }
                                    }
                                }
                                Text {
                                    anchors.centerIn: parent
                                    width: parent.width - 20
                                    visible: dialog.manual.items.count === 0
                                    text: dialog.manual.summary
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontCaption
                                    wrapMode: Text.Wrap
                                    horizontalAlignment: Text.AlignHCenter
                                }
                            }
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Text {
                            Layout.fillWidth: true
                            text: dialog.manual.detailFilename !== "" ? dialog.manual.detailFilename : dialog.text("preparation.remedy.pick")
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                            elide: Text.ElideMiddle
                        }
                        FxButton {
                            compact: true
                            label: dialog.text(dialog.detailsOpen ? "preparation.remedy.hide_details" : "preparation.remedy.details")
                            enabled: dialog.manual.detailFilename !== ""
                            onActivated: dialog.detailsOpen = !dialog.detailsOpen
                        }
                    }
                    Text { Layout.fillWidth: true; visible: dialog.manual.detailText !== ""; text: dialog.manual.detailText; textFormat: Text.PlainText; color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption; wrapMode: Text.Wrap }
                    Text { Layout.fillWidth: true; visible: dialog.manual.detailError !== ""; text: dialog.manual.detailError; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
                    Text { Layout.fillWidth: true; visible: dialog.detailsOpen && dialog.manual.detailRawError !== "" && dialog.manual.detailRawError !== dialog.manual.detailError; text: dialog.manual.detailRawError; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.WrapAnywhere }
                    Text { Layout.fillWidth: true; visible: dialog.detailsOpen && dialog.manual.sourcePath !== ""; text: dialog.manual.sourcePath; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.WrapAnywhere }
                    Text { Layout.fillWidth: true; visible: dialog.detailsOpen && dialog.manual.settingsText !== ""; text: dialog.manual.settingsText; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Text { text: dialog.text("preparation.remedy.gain"); color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption }
                        Slider {
                            id: gainSlider
                            objectName: "preparationGain"
                            Layout.fillWidth: true
                            from: 0
                            to: 1
                            stepSize: 1 / 360
                            value: dialog.manual.gainRatio
                            enabled: dialog.editable
                            wheelEnabled: false
                            activeFocusOnTab: true
                            Accessible.name: dialog.text("preparation.remedy.gain")
                            onMoved: dialog.manual.setGainFromRatio(value)
                            background: Rectangle {
                                x: gainSlider.leftPadding
                                y: gainSlider.topPadding + gainSlider.availableHeight / 2 - height / 2
                                width: gainSlider.availableWidth
                                height: 4
                                radius: 2
                                color: Shell.theme.border
                                Rectangle { width: gainSlider.visualPosition * parent.width; height: parent.height; radius: 2; color: Shell.theme.accent }
                            }
                            handle: Rectangle {
                                x: gainSlider.leftPadding + gainSlider.visualPosition * (gainSlider.availableWidth - width)
                                y: gainSlider.topPadding + gainSlider.availableHeight / 2 - height / 2
                                width: 16
                                height: 16
                                radius: Shell.theme.radiusMd
                                color: Shell.theme.surface
                                border.width: 2
                                border.color: gainSlider.activeFocus ? Shell.theme.focusRing : Shell.theme.accent
                            }
                        }
                        Text { Layout.preferredWidth: 70; text: (dialog.manual.gain > 0 ? "+" : "") + dialog.manual.gain.toFixed(2) + " dB"; color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption; horizontalAlignment: Text.AlignRight }
                        FxButton { compact: true; label: dialog.text("preparation.remedy.reset"); enabled: dialog.editable; onActivated: dialog.manual.gain = 0 }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        FxSwitch {
                            objectName: "preparationLimiter"
                            checked: dialog.manual.limiter
                            enabled: dialog.editable
                            accessibleName: dialog.text("tools.manual.limiter")
                            onToggled: function(on) {
                                if (on) limiterConfirm.open()
                                else dialog.manual.limiter = false
                            }
                        }
                        Text { text: dialog.text("tools.manual.limiter"); color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption }
                        Item { Layout.fillWidth: true }
                    }
                    Text { Layout.fillWidth: true; text: dialog.manual.measurementText; visible: text !== ""; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
                    Text { Layout.fillWidth: true; text: dialog.manual.previewStateText; visible: text !== ""; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }

                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: implicitHeight
                        spacing: 6
                        FxButton {
                            objectName: "preparationPreview"
                            compact: true
                            label: dialog.text(dialog.manual.busy && dialog.manual.jobPhase === "generating_preview"
                                               ? "preparation.remedy.generating_preview" : "preparation.remedy.generate_preview")
                            enabled: dialog.editable && dialog.manual.detailFilename !== ""
                            onActivated: dialog.manual.previewStart()
                        }
                        FxButton {
                            objectName: "preparationPlaySource"
                            compact: true
                            label: dialog.text("tools.manual.play_source")
                            enabled: dialog.manual.sourcePath !== "" && (!dialog.manual.busy || dialog.manual.jobPhase === "generating_preview")
                            onActivated: dialog.manual.playSource()
                        }
                        FxButton { objectName: "preparationPlayEffect"; compact: true; label: dialog.text("tools.manual.play_preview"); enabled: dialog.manual.previewReady && !dialog.manual.busy; onActivated: dialog.manual.playPreview() }
                        FxButton { compact: true; label: dialog.text("tools.manual.pause"); enabled: dialog.manual.player.playing; onActivated: dialog.manual.player.pause() }
                    }
                    Text { Layout.fillWidth: true; visible: dialog.manual.selected >= 0 && !dialog.manual.selectedRemediable; text: dialog.text("tools.manual.not_remediable"); color: Shell.theme.failure; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
                    Text { Layout.fillWidth: true; visible: dialog.manual.errorLabel !== ""; text: dialog.manual.errorLabel; textFormat: Text.PlainText; color: Shell.theme.failure; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
                    Text { Layout.fillWidth: true; visible: dialog.manual.jobStage !== ""; text: dialog.manual.jobStage; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
                    Repeater {
                        model: dialog.manual.failures
                        delegate: Text { required property string modelData; Layout.fillWidth: true; text: modelData; textFormat: Text.PlainText; color: Shell.theme.failure; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
                    }
                }
            }
            Rectangle {
                visible: dialog.manual.busy
                Layout.fillWidth: true
                Layout.preferredHeight: 4
                radius: 2
                color: Shell.theme.surfaceAlt
                Rectangle { width: parent.width * dialog.manual.progress; height: parent.height; radius: 2; color: Shell.theme.accent }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Item { Layout.fillWidth: true }
                PrimaryButton {
                    objectName: "preparationConfirmTrack"
                    label: dialog.text("tools.manual.prepare.confirm")
                    enabled: dialog.editable && dialog.manual.canExport
                    onActivated: {
                        if (dialog.manual.needsException) exceptionConfirm.open()
                        else dialog.manual.requestExport(false)
                    }
                }
                FxButton {
                    id: closeButton
                    objectName: "preparationClose"
                    label: dialog.text(dialog.manual.busy ? "preparation.remedy.cancel_task" : "preparation.remedy.close")
                    onActivated: dialog.closeOrCancel()
                }
            }
        }
    }

    Popup {
        id: limiterConfirm
        parent: dialog.contentItem
        anchors.centerIn: parent
        width: Math.min(480, dialog.width - 44)
        modal: true
        dim: false
        focus: true
        padding: 18
        closePolicy: Popup.CloseOnEscape
        onOpened: limiterReject.forceActiveFocus()
        background: Rectangle { color: Shell.theme.surface; radius: Shell.theme.radiusMd; border.width: 1; border.color: Shell.theme.borderStrong }
        contentItem: ColumnLayout {
            spacing: 12
            Text { Layout.fillWidth: true; text: dialog.text("preparation.remedy.limiter_title"); color: Shell.theme.text; font.pixelSize: 15; font.weight: Font.DemiBold; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: dialog.text("preparation.remedy.limiter_question"); color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: dialog.text("preparation.remedy.limiter_hint"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                FxButton { id: limiterReject; compact: true; label: dialog.text("preparation.remedy.limiter_reject"); onActivated: limiterConfirm.close() }
                PrimaryButton { label: dialog.text("preparation.remedy.limiter_accept"); enabled: dialog.editable; onActivated: { limiterConfirm.close(); dialog.manual.limiter = true } }
            }
        }
    }

    Popup {
        id: exceptionConfirm
        parent: dialog.contentItem
        anchors.centerIn: parent
        width: Math.min(480, dialog.width - 44)
        modal: true
        dim: false
        focus: true
        padding: 18
        closePolicy: Popup.CloseOnEscape
        onOpened: exceptionReject.forceActiveFocus()
        background: Rectangle { color: Shell.theme.surface; radius: Shell.theme.radiusMd; border.width: 1; border.color: Shell.theme.borderStrong }
        contentItem: ColumnLayout {
            spacing: 12
            Text { Layout.fillWidth: true; text: dialog.text("preparation.remedy.exception_title"); color: Shell.theme.text; font.pixelSize: 15; font.weight: Font.DemiBold; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: dialog.text(dialog.manual.loudnessStatus === "unmeasurable" ? "preparation.remedy.exception_unmeasurable" : "preparation.remedy.exception_unmet"); color: Shell.theme.text; font.pixelSize: Shell.theme.fontCaption; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: dialog.manual.settingsText; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: dialog.manual.measurementText; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: dialog.text("tools.manual.exception_hint"); color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontMicro; wrapMode: Text.Wrap }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                FxButton { id: exceptionReject; compact: true; label: dialog.text("tools.migration.cancel"); onActivated: exceptionConfirm.close() }
                PrimaryButton {
                    objectName: "preparationExceptionConfirm"
                    label: dialog.text("preparation.remedy.exception_accept")
                    enabled: dialog.editable && dialog.manual.canExport && dialog.manual.needsException
                    onActivated: { exceptionConfirm.close(); dialog.manual.confirmException() }
                }
            }
        }
    }

    Connections {
        target: dialog.manual
        function onStateChanged() {
            if (exceptionConfirm.opened && !dialog.manual.canExport) exceptionConfirm.close()
            if (limiterConfirm.opened && !dialog.editable) limiterConfirm.close()
        }
        function onParamsChanged() { exceptionConfirm.close(); dialog.manual.player.stop() }
    }
}
