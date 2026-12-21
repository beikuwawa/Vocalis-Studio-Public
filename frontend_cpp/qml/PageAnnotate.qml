// 01 音频标注（M5.3）：参考 GUIDE §4.1 的 6:6 结构，数据全部来自真实接口。
//
// 左 6：ASR 批量识别（状态/主值/16 段进度/选中样本块/最近识别/统计/下一步）
// 右 6：识别设置快照 + 待校对（逐条校对）
// 参考包的「置信度」在本产品没有对应数据源（ASR 日志不回置信度），
// 因此待校对判据用真实的人工确认位（reviewed），不编造数值。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
// qmllint disable import
// Qt 6.7.3 的 qmltypes 把 FileDialog 等同时登记在 QtQuick.Dialogs 与
// QtQuick.Controls（Qt 侧重复登记），对本行报 ambiguous type；运行时无碍。
import QtQuick.Dialogs
// qmllint enable import
import Vocalis 1.0

Item {
    id: page
    signal importRequested()
    signal reviewRequested()
    property var localAsr: null
    readonly property string asrScope: Shell.client.openedPath + "/" + Shell.training.currentSpeakerId
    onAsrScopeChanged: localAsr = null
    Connections {
        target: Shell.annotate
        function onAsrSettingsSaved() { if (page.visible) page.localAsr = null }
    }

    AnnotationReviewDialog { id: annotationEditor; controller: Shell.annotate.editor }
    Connections {
        target: Shell.annotate.editor
        function onOpenRequested() { if (page.visible) annotationEditor.open() }
        function onCloseRequested() { annotationEditor.close() }
    }
    Popup {
        id: candidatePartialPrompt
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(470, (parent ? parent.width : 502) - 32)
        modal: true; dim: true; focus: true; padding: 20
        visible: page.visible && Shell.annotate.candidateConfirmVisible
        closePolicy: Popup.NoAutoClose
        onOpened: candidateNo.forceActiveFocus()
        background: Rectangle { color: Shell.theme.surface; radius: 12; border.width: 1; border.color: Shell.theme.border }
        contentItem: ColumnLayout {
            spacing: 14
            Keys.onEscapePressed: Shell.annotate.cancelCandidateAdopt()
            Text { Layout.fillWidth: true; text: I18n.language !== "" ? I18n.text("annotation.editor.partial_title") : ""; textFormat: Text.PlainText; color: Shell.theme.text; font.pixelSize: 17; font.weight: Font.DemiBold; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: Shell.annotate.candidateConfirmText; textFormat: Text.PlainText; color: Shell.theme.textSecondary; wrapMode: Text.Wrap }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                PrimaryButton { id: candidateNo; label: I18n.language !== "" ? I18n.text("annotation.editor.no") : ""; onActivated: Shell.annotate.cancelCandidateAdopt() }
                FxButton { label: I18n.language !== "" ? I18n.text("annotation.editor.partial_yes") : ""; onActivated: Shell.annotate.confirmCandidateAdopt() }
            }
        }
    }

    FileDialog {
        id: exportDialog
        objectName: "annotateExportDialog"
        title: I18n.language !== "" ? I18n.text("flow.asr.export_list") : ""
        fileMode: FileDialog.SaveFile
        defaultSuffix: "list"
        onAccepted: Shell.annotate.exportList(selectedFile)
    }

    component Stat: ColumnLayout {        id: stat
        property string labelKey: ""
        property string value: ""
        Layout.fillWidth: true
        spacing: 2
        I18nText {
            catalogKey: stat.labelKey
            font.pixelSize: Shell.theme.fontMicro
            color: Shell.theme.textSecondary
            Layout.fillWidth: true
        }
        Text {
            text: stat.value
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontBody
            font.weight: Font.DemiBold
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
    }

    component SpecField: ColumnLayout {
        id: spec
        property string labelKey: ""
        property string value: ""
        Layout.fillWidth: true
        spacing: 2
        I18nText {
            catalogKey: spec.labelKey
            font.pixelSize: Shell.theme.fontCaption
            color: Shell.theme.textSecondary
            Layout.fillWidth: true
        }
        Text {
            text: spec.value
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontBody
            font.weight: Font.Medium
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
    }

    ScrollView {
        id: pageScroll
        anchors.fill: parent
        contentWidth: availableWidth
        clip: true
        ScrollBar.vertical: VScrollBar { }

        ColumnLayout {
            width: pageScroll.availableWidth - 48
            x: 24
            y: 16
            spacing: Shell.theme.spaceMd

            PageHeader {
                kicker: Shell.annotate.projectLabel
                title: I18n.language !== "" ? I18n.text("flow.page.annotate") : ""
                subtitle: Shell.annotate.metaLabel
                status: Shell.annotate.statusLabel
                stageText: "01"
                previewVisible: true
                previewObjectName: "annotatePreviewSwitch"
                previewLabel: I18n.language !== "" ? I18n.text("flow.preview.switch") : ""
                previewChecked: Shell.failurePreview
                secondaryLabel: I18n.language !== ""
                                ? I18n.text(Shell.annotate.canCancelRead
                                           ? "flow.asr.cancel" : "flow.asr.reload")
                                : ""
                secondaryEnabled: Shell.annotate.hasSession
                secondaryObjectName: Shell.annotate.canCancelRead
                                     ? "annotateCancelButton" : "annotateReloadButton"
                onSecondaryTriggered: Shell.annotate.canCancelRead
                                      ? Shell.annotate.cancelAsr()
                                      : Shell.annotate.reload()
                onPreviewToggled: Shell.setFailurePreview(on)
            }

            FailureBar {
                visible: Shell.failurePreview
                text: I18n.language !== "" ? I18n.text("flow.fail.asr") : ""
                actionLabel: I18n.homeClose
                onActionTriggered: Shell.setFailurePreview(false)
            }

            FailureBar {
                visible: !Shell.failurePreview && Shell.annotate.errorLabel !== ""
                text: Shell.annotate.errorLabel
                actionLabel: I18n.homeClose
                onActionTriggered: Shell.annotate.reload()
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: Shell.theme.spaceLg

                // ---------------- 左 6：ASR 批量识别 ----------------
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.alignment: Qt.AlignTop
                    Layout.horizontalStretchFactor: 6
                    spacing: Shell.theme.spaceMd

                    PanelCard {
                        glassRecompute: pageScroll.contentItem.contentY  // qmllint disable missing-property

                        Layout.fillWidth: true
                        title: I18n.language !== "" ? I18n.text("flow.asr.card") : ""
                        subtitle: Shell.annotate.metaLabel
                        statusText: Shell.annotate.statusLabel
                        statusColor: Shell.annotate.busy
                                     ? Shell.theme.stageSelected
                                     : Shell.annotate.asrDone ? Shell.theme.success
                                                              : Shell.theme.textSecondary

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text {
                                    text: Shell.annotate.totalLabel
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontDisplay
                                    font.weight: Font.DemiBold
                                }
                                Text {
                                    text: Shell.annotate.durationLabel
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontCaption
                                }
                            }

                            AsrRecognitionControls {
                                settings: page.localAsr || Shell.annotate.savedAsrSettings
                                settingsReady: Shell.annotate.asrSettingsLoaded
                                actionName: "annotateRunButton"
                                actionLabel: I18n.text("flow.asr.run")
                                canStart: Shell.annotate.canRun
                                running: Shell.annotate.busy
                                canCancel: Shell.annotate.canCancelRead
                                progress: Shell.annotate.progress
                                statusText: Shell.annotate.statusLabel
                                errorText: Shell.annotate.asrSettingsError
                                onEdited: function(next) { page.localAsr = next }
                                onStartRequested: function(next) { Shell.annotate.runAsr(next) }
                                onCancelRequested: Shell.annotate.cancelAsr()
                            }

                            // ---- 选中样本块：播放 + 波形 + 文本 + 校对动作 ----
                            Rectangle {
                                Layout.fillWidth: true
                                implicitHeight: sampleBlock.implicitHeight + 2 * Shell.theme.spaceMd
                                radius: Shell.theme.radiusMd
                                color: Shell.theme.surfaceAlt
                                border.width: 0

                                ColumnLayout {
                                    id: sampleBlock
                                    anchors.fill: parent
                                    anchors.margins: Shell.theme.spaceMd
                                    spacing: Shell.theme.spaceSm

                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: Shell.theme.spaceSm
                                        PrimaryButton {
                                            objectName: "annotatePlayButton"
                                            label: Shell.annotate.player.playing
                                                   ? I18n.audioPause : I18n.audioPlay
                                            enabled: Shell.annotate.hasWaveform
                                            onActivated: Shell.annotate.togglePlay()
                                        }
                                        Text {
                                            text: Shell.annotate.selectedName
                                            color: Shell.theme.text
                                            font.pixelSize: Shell.theme.fontBody
                                            font.weight: Font.Medium
                                            elide: Text.ElideMiddle
                                            Layout.fillWidth: true
                                        }
                                        Text {
                                            text: Shell.annotate.selectedDuration
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: Shell.theme.fontCaption
                                        }
                                        Text {
                                            text: Shell.annotate.selectedStatus
                                            color: Shell.failurePreview
                                                   ? Shell.theme.failure : Shell.theme.warning
                                            font.pixelSize: Shell.theme.fontMicro
                                            font.weight: Font.DemiBold
                                        }
                                    }

                                    Item {
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: 64
                                        WaveformItem {
                                            anchors.fill: parent
                                            peaksPath: Shell.annotate.waveformPath
                                            peaksSha256: Shell.annotate.waveformSha256
                                            durationMs: Shell.annotate.player.durationMs
                                            waveColor: Shell.theme.accent
                                            tickColor: Shell.theme.textSecondary
                                            baselineColor: Shell.theme.border
                                        }
                                        Rectangle {
                                            visible: Shell.annotate.hasWaveform
                                            x: Shell.annotate.player.positionRatio * parent.width - 1
                                            width: 2
                                            height: parent.height
                                            color: Shell.theme.accentText
                                        }
                                        // 波形点击定位：此前只有播放位置线，没有点击面。
                                        MouseArea {
                                            objectName: "annotateWaveformSeek"
                                            anchors.fill: parent
                                            enabled: Shell.annotate.hasWaveform
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: function(mouse) {
                                                Shell.annotate.seekRatio(
                                                    Math.min(1, Math.max(0, mouse.x / width)))
                                            }
                                        }
                                    }

                                    FxTextField {
                                        id: sampleText
                                        Layout.fillWidth: true
                                        text: Shell.annotate.textDraft
                                        placeholderText: I18n.language !== ""
                                                         ? I18n.text("flow.asr.no_text") : ""
                                        onTextEdited: Shell.annotate.setTextDraft(text)
                                    }

                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: Shell.theme.spaceSm
                                        FxButton {
                                            label: I18n.language !== ""
                                                   ? I18n.text("flow.asr.save_text") : ""
                                            enabled: Shell.annotate.canSaveText
                                            onActivated: Shell.annotate.saveDraftText()
                                        }
                                        FxButton {
                                            objectName: "annotateConfirmButton"
                                            label: I18n.language !== ""
                                                   ? I18n.text("flow.asr.confirm_text") : ""
                                            enabled: Shell.annotate.selectedRow >= 0
                                            onActivated: Shell.annotate.confirmSelected()
                                        }
                                        Item { Layout.fillWidth: true }
                                    }
                                }
                            }

                            // ---- 最近识别（内部滚动 196）----
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceXs
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: Shell.theme.spaceSm
                                    I18nText {
                                        catalogKey: "flow.asr.list"
                                        font.pixelSize: Shell.theme.fontCaption
                                        font.weight: Font.DemiBold
                                    }
                                    Item { Layout.fillWidth: true }
                                }
                                ListView {
                                    id: recentList
                                    // 空列表会被渲染成一排空白条，看起来像坏表格：无行时直接收起。
                                    visible: Shell.annotate.rows.count > 0
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 196
                                    Layout.minimumHeight: 196
                                    Layout.maximumHeight: 196
                                    clip: true
                                    spacing: 2
                                    model: Shell.annotate.rows
                                    ScrollBar.vertical: VScrollBar { compact: true }
                                    delegate: Rectangle {
                                        required property int index
                                        required property string nameLabel
                                        required property string durationLabel
                                        required property string textLabel
                                        required property string statusLabel
                                        required property bool failed
                                        width: recentList.width
                                        height: 30
                                        radius: Shell.theme.radiusSm
                                        color: index === Shell.annotate.selectedRow
                                               ? Shell.theme.tint : Shell.theme.surfaceAlt
                                        TapHandler {
                                            acceptedButtons: Qt.LeftButton
                                            onTapped: Shell.annotate.selectRow(index)
                                        }
                                        RowLayout {
                                            anchors.fill: parent
                                            anchors.leftMargin: Shell.theme.spaceSm
                                            anchors.rightMargin: Shell.theme.spaceSm
                                            spacing: Shell.theme.spaceSm
                                            Text {
                                                text: nameLabel
                                                color: Shell.theme.text
                                                font.pixelSize: Shell.theme.fontMicro
                                                elide: Text.ElideMiddle
                                                Layout.preferredWidth: 110
                                            }
                                            Text {
                                                text: durationLabel
                                                color: Shell.theme.textSecondary
                                                font.pixelSize: Shell.theme.fontMicro
                                                Layout.preferredWidth: 44
                                            }
                                            Text {
                                                text: textLabel
                                                color: Shell.theme.textSecondary
                                                font.pixelSize: Shell.theme.fontMicro
                                                elide: Text.ElideRight
                                                Layout.fillWidth: true
                                            }
                                            Text {
                                                text: Shell.failurePreview && index === 0
                                                      ? (I18n.language !== ""
                                                         ? I18n.text("flow.fail.row.timeout") : "")
                                                      : statusLabel
                                                color: Shell.failurePreview && index === 0
                                                       ? Shell.theme.failure
                                                       : failed ? Shell.theme.failure
                                                                : Shell.theme.success
                                                font.pixelSize: Shell.theme.fontMicro
                                                font.weight: Font.Medium
                                            }
                                        }
                                    }
                                }
                            }

                            // 最近识别空态：与列表占同一块高度，避免卡片塌缩跳动。
                            Text {
                                visible: Shell.annotate.rows.count === 0
                                text: I18n.language !== "" ? I18n.text("flow.asr.no_text") : ""
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontCaption
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                                Layout.fillWidth: true
                                Layout.preferredHeight: 196
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceXl
                                Stat { labelKey: "flow.stat.total_duration"; value: Shell.annotate.totalDurationText }
                                Stat { labelKey: "flow.stat.model"; value: Shell.annotate.modelLabel }
                                Stat { labelKey: "flow.stat.reviewed_cap"; value: Shell.annotate.reviewedCountText }
                                Stat { labelKey: "flow.stat.pending_cap"; value: Shell.annotate.pendingCountText }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Text {
                                    text: Shell.annotate.listPathLabel
                                    visible: Shell.annotate.listPathLabel !== ""
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideMiddle
                                    Layout.fillWidth: true
                                }
                                FxButton {
                                    objectName: "annotateOpenListButton"
                                    label: I18n.language !== "" ? I18n.text("flow.asr.open_list") : ""
                                    enabled: Shell.annotate.listPath !== ""
                                    onActivated: Shell.openLocalPath(Shell.annotate.listPath)
                                }
                                FxButton {
                                    objectName: "annotateExportListButton"
                                    label: I18n.language !== "" ? I18n.text("flow.asr.export_list") : ""
                                    enabled: Shell.annotate.revision !== ""
                                    onActivated: exportDialog.open()
                                }
                                FxButton {
                                    objectName: "annotateImportListButton"
                                    label: I18n.language !== "" ? I18n.text("flow.asr.import_list") : ""
                                    enabled: Shell.annotate.hasSession && !Shell.annotate.importBusy
                                    onActivated: page.importRequested()
                                }
                                Text {
                                    text: Shell.annotate.countLabel
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                }
                            }

                            Text {
                                visible: Shell.openPathError !== ""
                                text: Shell.openPathError
                                color: Shell.theme.failure
                                font.pixelSize: Shell.theme.fontMicro
                                Layout.fillWidth: true
                            }

                            // ---- 未采纳的 ASR 候选修订 ----
                            Repeater {
                                model: Shell.annotate.candidateRows
                                delegate: RowLayout {
                                    required property int index
                                    Layout.fillWidth: true
                                    spacing: Shell.theme.spaceSm
                                    Rectangle {
                                        Layout.preferredWidth: 6
                                        Layout.preferredHeight: 6
                                        radius: 3
                                        color: Shell.theme.warning
                                    }
                                    Text {
                                        text: modelData
                                        color: Shell.theme.text
                                        font.pixelSize: Shell.theme.fontMicro
                                        elide: Text.ElideRight
                                        Layout.fillWidth: true
                                    }
                                    FxButton {
                                        objectName: "annotateAdoptButton"
                                        enabled: !Shell.annotate.candidateAdoptBusy
                                        label: I18n.language !== ""
                                               ? I18n.text("flow.asr.adopt") : ""
                                        onActivated: Shell.annotate.adoptCandidateAt(index)
                                    }
                                    FxButton {
                                        label: I18n.language !== "" ? I18n.text("annotation.editor.open") : ""
                                        enabled: !Shell.annotate.candidateAdoptBusy
                                        onActivated: Shell.annotate.openCandidateReviewAt(index)
                                    }
                                }
                            }
                        }
                    }
                }

                // ---------------- 右 6：识别设置 + 待校对 ----------------
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.alignment: Qt.AlignTop
                    Layout.horizontalStretchFactor: 6
                    spacing: Shell.theme.spaceMd

                    PanelCard {
                        glassRecompute: pageScroll.contentItem.contentY  // qmllint disable missing-property

                        Layout.fillWidth: true
                        title: I18n.language !== "" ? I18n.text("flow.asr.settings") : ""
                        subtitle: I18n.language !== "" ? I18n.text("flow.asr.settings_sub") : ""

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd

                            GridLayout {
                                Layout.fillWidth: true
                                columns: 2
                                columnSpacing: Shell.theme.spaceXl
                                rowSpacing: Shell.theme.spaceMd
                                SpecField { labelKey: "flow.field.model"; value: Shell.annotate.modelLabel }
                                SpecField { labelKey: "flow.field.language"; value: Shell.annotate.languageLabel }
                                SpecField { labelKey: "flow.field.device"; value: Shell.annotate.deviceLabel }
                                SpecField { labelKey: "flow.field.output"; value: Shell.annotate.outputLabel }
                            }

                            FxButton {
                                visible: page.localAsr !== null
                                label: I18n.text("common.save")
                                enabled: Shell.annotate.hasSession && !Shell.annotate.busy
                                onActivated: {
                                    Shell.annotate.setAsrSettings(page.localAsr)
                                    Shell.annotate.saveAsrSettings()
                                }
                            }
                        }
                    }

                    PanelCard {
                        glassRecompute: pageScroll.contentItem.contentY  // qmllint disable missing-property

                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        title: I18n.language !== "" ? I18n.text("flow.review.card") : ""
                        subtitle: I18n.language !== "" ? I18n.text("flow.review.sub") : ""
                        statusText: Shell.annotate.pendingLabel
                        statusColor: Shell.theme.warning

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text {
                                    // 无待校对行时不显示“—”：与下方空态文案重复，且像缺数据。
                                    visible: Shell.annotate.pendingRows.count > 0
                                    text: Shell.annotate.reviewRatio
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontDisplay
                                    font.weight: Font.DemiBold
                                }
                                I18nText {
                                    catalogKey: "flow.review.hint"
                                    font.pixelSize: Shell.theme.fontCaption
                                    color: Shell.theme.textSecondary
                                    Layout.fillWidth: true
                                }
                            }

                            ListView {
                                id: reviewList
                                // 无待校对行时收起列表，避免一条空面板占 220px。
                                visible: Shell.annotate.pendingRows.count > 0
                                Layout.fillWidth: true
                                Layout.preferredHeight: 220
                                Layout.minimumHeight: 220
                                Layout.maximumHeight: 220
                                clip: true
                                spacing: 4
                                // 模型侧过滤（AnnotatePendingModel）：只出待复核行，
                                // 携带原始行号；不再用 visible/height 隐藏 delegate
                                //（隐藏行会占委托、列表留空洞）。
                                model: Shell.annotate.pendingRows
                                ScrollBar.vertical: VScrollBar { compact: true }
                                delegate: Rectangle {
                                    required property int rowIndex
                                    required property string nameLabel
                                    required property string durationLabel
                                    width: reviewList.width
                                    height: 34
                                    radius: Shell.theme.radiusSm
                                    color: Shell.theme.surfaceAlt
                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: Shell.theme.spaceSm
                                        anchors.rightMargin: Shell.theme.spaceSm
                                        spacing: Shell.theme.spaceSm
                                        Rectangle {
                                            Layout.preferredWidth: 6
                                            Layout.preferredHeight: 6
                                            radius: 3
                                            color: Shell.theme.warning
                                        }
                                        Text {
                                            text: nameLabel
                                            color: Shell.theme.text
                                            font.pixelSize: Shell.theme.fontCaption
                                            elide: Text.ElideMiddle
                                            Layout.fillWidth: true
                                        }
                                        Text {
                                            text: durationLabel
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: Shell.theme.fontMicro
                                        }
                                        FxButton {
                                            objectName: "annotateRowReview"
                                            label: I18n.language !== ""
                                                   ? I18n.text("flow.review.one") : ""
                                            onActivated: Shell.annotate.selectRow(rowIndex)
                                        }
                                    }
                                }
                            }

                            Text {
                                visible: Shell.annotate.pendingRows.count === 0
                                text: I18n.language !== ""
                                      ? I18n.text("flow.review.empty") : ""
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontCaption
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                                Layout.fillWidth: true
                                Layout.preferredHeight: 120
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                FxButton {
                                    objectName: "annotationReviewOpen"
                                    label: I18n.language !== "" ? I18n.text("annotation.editor.open") : ""
                                    enabled: Shell.annotate.hasSession && !Shell.annotate.busy && !Shell.annotate.importBusy
                                    onActivated: page.reviewRequested()
                                }
                                Item { Layout.fillWidth: true }
                            }
                        }
                    }
                }
            }
        }
    }
}
