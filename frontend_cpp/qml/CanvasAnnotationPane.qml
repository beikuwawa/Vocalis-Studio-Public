import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: pane
    required property bool datasetMode
    signal closeReady()
    readonly property var editor: Shell.annotate.editor
    readonly property string speaker: Shell.training.currentSpeakerId
    readonly property string directory: Shell.training.draftAudioDir
    readonly property bool ready: Shell.canvasSpeakerReady && Shell.annotate.snapshotSpeaker === speaker
    readonly property string sourceKey: ready && (datasetMode || Shell.annotate.revision)
        ? JSON.stringify([speaker, Shell.annotate.revision, datasetMode ? directory : ""]) : ""
    property string loadingKey: ""
    property bool mounted: false
    property bool closing: false

    function loadRows() {
        if (!mounted || closing || !sourceKey || loadingKey === sourceKey || editor.busy) return
        if (!datasetMode && editor.active) return
        loadingKey = sourceKey
        editor.openCanvas(speaker, datasetMode, directory)
    }
    function requestClose() {
        if (!editor.active) { closeReady(); return }
        if (editor.closeConfirm) editor.continueEditing()
        else if (editor.partialConfirm) editor.cancelPartial()
        else if (editor.busy) closing = true
        else editor.requestClose()
    }
    function listen(index) {
        editor.selectRow(index)
        if (editor.selected !== index) return
        if (editor.player.currentItemId !== editor.selectedId)
            editor.player.load(editor.selectedId, editor.selectedPath, 0)
        editor.player.toggle()
    }
    Component.onCompleted: { mounted = true; loadRows() }
    onSourceKeyChanged: loadRows()
    Connections {
        target: pane.editor
        function onChanged() {
            if (!pane.editor.active || pane.editor.busy) return
            if (pane.closing) {
                pane.closing = false
                if (!pane.editor.errorText) pane.editor.requestClose()
            } else if (pane.datasetMode && pane.loadingKey !== pane.sourceKey) {
                Qt.callLater(pane.loadRows)
            }
        }
        function onSaved(revision) {
            // 有其它输入草稿时训练控制器会忽略后台事件。仅采纳本次显式保存的同人清单。
            if (Shell.training.draftDirty && revision.speaker_id === pane.speaker)
                Shell.training.applyImportedAnnotation({
                    project: {speaker_id: revision.speaker_id},
                    imported: {input_revision: revision.input_revision},
                    ready: true, list_path: revision.metadata.list_path,
                    audio_dir: revision.metadata.audio_dir || ""
                })
        }
        function onCloseRequested() { pane.closing = true; pane.closeReady() }
    }

    FolderDialog {
        id: folder
        title: qsTr("选择音频目录")
        onAccepted: if (pane.ready) Shell.training.setDraftField(0, Shell.localPath(selectedFolder))
    }
    component LabelLine: Text {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontBody
        textFormat: Text.PlainText
        elide: Text.ElideRight
        ToolTip.visible: truncated && hover.hovered
        ToolTip.text: text
        HoverHandler { id: hover }
    }
    component Heading: LabelLine {
        font.pixelSize: Shell.theme.fontSubtitle
        font.weight: Font.DemiBold
        color: Shell.theme.text
    }
    component Surface: Rectangle {
        radius: Shell.theme.radiusLg
        color: Shell.theme.surface
        border.color: Shell.theme.border
        Layout.fillHeight: true
        Layout.minimumWidth: 0
    }
    RowLayout {
        anchors.fill: parent
        spacing: Shell.theme.spaceMd
        Surface {
            visible: pane.datasetMode
            Layout.preferredWidth: Math.min(462, Math.max(275, pane.width * .36))
            ScrollView {
                id: settingsView
                anchors.fill: parent
                anchors.margins: 18
                clip: true
                contentWidth: availableWidth
                ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ColumnLayout {
                    width: settingsView.availableWidth
                    spacing: Shell.theme.spaceMd
                    RowLayout {
                        Layout.fillWidth: true
                        Heading { text: qsTr("目标目录") }
                        FxButton {
                            objectName: "canvasDatasetFolder"
                            tier: "header"; label: qsTr("更换")
                            enabled: pane.ready && !Shell.annotate.busy && !Shell.trainingWorkflowSaving && !Shell.training.busy
                            onActivated: folder.open()
                        }
                    }
                    LabelLine {
                        text: pane.directory || qsTr("请选择音频目录")
                        wrapMode: Text.WrapAnywhere
                        maximumLineCount: 3
                        elide: Text.ElideRight
                    }
                    Rectangle { Layout.fillWidth: true; height: 1; color: Shell.theme.border }
                    Loader {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        active: pane.datasetMode
                        sourceComponent: AsrRecognitionControls {
                            settings: Shell.annotate.asrSettings
                            settingsReady: pane.ready && Shell.annotate.asrSettingsLoaded
                            actionBelow: true
                            expanded: true
                            actionName: "canvasAsr"
                            actionLabel: qsTr("启动 ASR 打标")
                            canStart: pane.ready && Shell.annotate.hasSession && !!pane.directory
                                      && !Shell.trainingWorkflowSaving && !Shell.training.busy
                            running: Shell.annotate.busy
                            canCancel: Shell.annotate.canCancelRead
                            progress: Shell.annotate.progress
                            statusText: Shell.annotate.statusLabel
                            errorText: Shell.annotate.asrSettingsError || Shell.annotate.errorLabel
                                       || Shell.workspaceError || Shell.training.errorLabel
                            onEdited: function(next) { Shell.annotate.setAsrSettings(next) }
                            onStartRequested: function(next) { Shell.saveTrainingWorkflow("asr", next) }
                            onCancelRequested: Shell.annotate.cancelAsr()
                        }
                    }
                }
            }
        }
        Surface {
            Layout.fillWidth: true
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 16
                spacing: Shell.theme.spaceSm
                RowLayout {
                    Layout.fillWidth: true
                    Heading { text: pane.datasetMode ? qsTr("音频与识别文本") : qsTr("标注条目") }
                    FxTextField {
                        id: seek
                        objectName: "canvasLabelIndex"
                        Layout.preferredWidth: 84
                        visible: !pane.datasetMode
                        placeholderText: qsTr("序号")
                        validator: IntValidator { bottom: 1; top: entries.count }
                        onAccepted: if (acceptableInput) {
                            pane.editor.selectRow(Number(text) - 1)
                            entries.positionViewAtIndex(pane.editor.selected, ListView.Contain)
                            selectAll()
                        }
                    }
                }
                LabelLine {
                    visible: !pane.datasetMode && !!Shell.annotate.listPath
                    text: Shell.annotate.listPath
                    elide: Text.ElideMiddle
                    font.pixelSize: Shell.theme.fontCaption
                }
                ListView {
                    id: entries
                    objectName: pane.datasetMode ? "canvasDatasetRows" : "canvasLabelRows"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    spacing: 4
                    model: pane.editor.active && pane.editor.loaded ? pane.editor.rows : null
                    currentIndex: pane.editor.selected
                    boundsBehavior: Flickable.StopAtBounds
                    ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                    delegate: Rectangle {
                        id: rowItem
                        required property int index
                        required property string itemId
                        required property string nameLabel
                        required property string textLabel
                        readonly property bool chosen: pane.editor.selected === index
                        objectName: "canvasEntry" + index
                        width: entries.width - 12
                        height: 70
                        radius: Shell.theme.radiusMd
                        color: chosen ? Shell.theme.tint : rowHover.hovered ? Shell.theme.surfaceAlt : "transparent"
                        HoverHandler { id: rowHover }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: pane.editor.selectRow(rowItem.index)
                        }
                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10; anchors.rightMargin: 10
                            spacing: 10
                            LabelLine {
                                text: rowItem.index + 1
                                Layout.fillWidth: false
                                Layout.preferredWidth: 42
                                horizontalAlignment: Text.AlignHCenter
                                color: rowItem.chosen ? Shell.theme.accentText : Shell.theme.textSecondary
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                spacing: 3
                                LabelLine { text: rowItem.nameLabel; color: Shell.theme.text; font.weight: Font.DemiBold }
                                LabelLine {
                                    objectName: "canvasEntryText" + rowItem.index
                                    text: rowItem.textLabel || (pane.datasetMode ? qsTr("尚无识别文本") : qsTr("文本为空"))
                                    color: rowItem.textLabel ? Shell.theme.textSecondary : Shell.theme.textDisabled
                                }
                            }
                            FxButton {
                                objectName: "canvasRowPlay" + rowItem.index
                                tier: "header"
                                enabled: !pane.editor.editingLocked
                                label: rowItem.chosen && pane.editor.player.playing ? qsTr("暂停") : qsTr("试听")
                                onActivated: pane.listen(rowItem.index)
                            }
                        }
                    }
                    LabelLine {
                        anchors.centerIn: parent
                        width: parent.width - 28
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                        visible: !entries.count
                        text: pane.editor.active && pane.editor.busy ? qsTr("正在读取条目…")
                            : !pane.datasetMode ? qsTr("暂无标注，请在画布导入 .list 或在数据集启动 ASR 打标。")
                            : pane.directory ? qsTr("当前目录没有可识别的音频。") : qsTr("选择目录后在这里试听音频。")
                    }
                }
                LabelLine {
                    visible: !!text
                    color: Shell.theme.failure
                    wrapMode: Text.WrapAnywhere
                    text: pane.editor.active ? pane.editor.errorText || pane.editor.player.lastErrorDetail : ""
                }
            }
        }
        Surface {
            visible: !pane.datasetMode
            Layout.preferredWidth: Math.max(274, pane.width * .43)
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 18
                spacing: Shell.theme.spaceMd
                Heading { text: qsTr("目标目录") }
                LabelLine {
                    text: pane.directory || qsTr("尚未关联目录")
                    wrapMode: Text.WrapAnywhere; maximumLineCount: 3
                }
                Heading { text: qsTr("当前音频") }
                LabelLine {
                    text: entries.count ? pane.editor.selectedPath : "—"
                    wrapMode: Text.WrapAnywhere; maximumLineCount: 3
                }
                RowLayout {
                    Layout.fillWidth: true
                    Heading { text: qsTr("标注文本") }
                    LabelLine {
                        Layout.fillWidth: false
                        text: pane.editor.busy && pane.editor.dirty ? qsTr("正在保存…")
                            : pane.editor.dirty ? qsTr("修改未保存")
                            : pane.editor.loaded ? qsTr("已保存") : ""
                        color: pane.editor.dirty ? Shell.theme.accentText : Shell.theme.textSecondary
                    }
                }
                ScrollView {
                    Layout.fillWidth: true; Layout.fillHeight: true
                    Layout.minimumHeight: 80
                    clip: true
                    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                    ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                    TextArea {
                        id: edit
                        objectName: "canvasLabelText"
                        readOnly: !pane.editor.active || !pane.editor.loaded || !pane.editor.selectedEditable
                        text: entries.count ? pane.editor.selectedText : ""
                        textFormat: TextEdit.PlainText
                        selectByMouse: true
                        wrapMode: TextEdit.Wrap
                        padding: 12
                        font.pixelSize: Shell.theme.fontBody
                        color: Shell.theme.text
                        selectionColor: Shell.theme.tint
                        selectedTextColor: Shell.theme.text
                        onTextChanged: if (activeFocus && !readOnly && entries.count)
                                           pane.editor.setSelectedText(text)
                        background: Rectangle {
                            color: Shell.theme.surfaceAlt; radius: Shell.theme.radiusMd
                            border.color: edit.activeFocus ? Shell.theme.accent : Shell.theme.border
                        }
                    }
                }
                PrimaryButton {
                    objectName: "canvasLabelSave"
                    Layout.fillWidth: true
                    label: qsTr("保存修改")
                    enabled: pane.editor.active && pane.editor.canSave
                    onActivated: pane.editor.requestSave()
                }
            }
        }
    }

    FxDialog {
        parent: Overlay.overlay
        visible: pane.editor.active && (pane.editor.closeConfirm || pane.editor.partialConfirm)
        readonly property bool partial: pane.editor.partialConfirm
        title: I18n.text(partial ? "annotation.editor.partial_title" : "annotation.editor.unsaved_title")
        description: partial ? pane.editor.partialText : I18n.text("annotation.editor.unsaved_body")
        closePolicy: Popup.NoAutoClose
        onOpened: contentItem.forceActiveFocus()
        onEscapePressed: pane.requestClose()
        actions: [
            FxButton {
                label: I18n.text(pane.editor.partialConfirm ? "annotation.editor.no" : "annotation.editor.continue")
                onActivated: pane.requestClose()
            },
            FxButton {
                objectName: "canvasDiscardChanges"
                visible: !pane.editor.partialConfirm
                label: I18n.text("annotation.editor.discard")
                onActivated: pane.editor.discardClose()
            },
            PrimaryButton {
                objectName: "canvasConfirmSave"
                label: I18n.text(pane.editor.partialConfirm ? "annotation.editor.partial_yes" : "annotation.editor.save")
                onActivated: pane.editor.partialConfirm ? pane.editor.confirmPartial() : pane.editor.saveAndClose()
            }
        ]
    }
}

