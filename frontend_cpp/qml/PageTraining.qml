// 训练页（M5.2）：按参考 03 的 6:6 结构重排 —— 左训练设置、右训练任务/最近音频。
// 数据仍全部来自 Shell.training / Shell.audio；不新增后端接口。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: page

    component Field: ColumnLayout {
        id: field
        property string label
        property var value
        Layout.fillWidth: true
        spacing: 2
        Text {
            text: field.label
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontMicro
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
        Text {
            text: field.value
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontBody
            font.weight: Font.Medium
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
    }

    // 可选字段（2026-11-04）：controller 早就有 speakerLabels/speakerIndex 与
    // selectSpeaker()，但训练页只把当前值显示成一行文字，多说话人项目换不了人。
    // 与外观页的字段行同一绑定纪律：currentIndex 绑业务属性，onActivated 回写
    // 业务属性（不回写 currentIndex，否则绑定被打断）。
    component SelectField: ColumnLayout {
        id: sel
        property string label
        property var model: []
        property int currentIndex: 0
        property string comboObjectName: ""
        signal activated(int index)
        Layout.fillWidth: true
        spacing: 2

        Text {
            text: sel.label
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontMicro
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
        FxComboBox {
            objectName: sel.comboObjectName
            Layout.fillWidth: true
            model: sel.model
            currentIndex: sel.currentIndex
            // FxComboBox 不会自己取当前项文案；漏了这行就是一排空白框。
            label: currentIndex >= 0 && currentIndex < model.length
                   ? model[currentIndex] : ""
            accessibleName: sel.label
            onActivated: function (index) { sel.activated(index) }
        }
    }

    component Metric: ColumnLayout {
        id: metric
        property string label
        property var value
        Layout.fillWidth: true
        spacing: 0
        Text {
            text: metric.label
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontMicro
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
        Text {
            text: metric.value
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontBody
            font.weight: Font.DemiBold
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
    }

    ScrollView {
        id: pageScroll
        ScrollBar.vertical: VScrollBar { }
        anchors.fill: parent
        contentWidth: availableWidth
        clip: true

        ColumnLayout {
            width: pageScroll.availableWidth - 48
            x: 24
            y: 16
            spacing: Shell.theme.spaceMd

            PageHeader {
                kicker: Shell.training.projectName
                title: I18n.language !== "" ? I18n.text("training.page_title") : ""
                subtitle: Shell.training.projectMeta
                status: Shell.training.statusLabel
                stageText: "03"
                secondaryLabel: I18n.language !== "" ? I18n.text("training.draft_save") : ""
                secondaryEnabled: Shell.training.canSaveDraft
                primaryLabel: Shell.training.canCancel
                              ? (I18n.language !== "" ? I18n.text("training.cancel") : "")
                              : (I18n.language !== "" ? I18n.text("training.submit_sovits") : "")
                primaryEnabled: Shell.training.canCancel || Shell.training.canSubmitTraining
                primaryObjectName: "trainingSubmitButton"
                previewVisible: true
                previewObjectName: "trainingPreviewSwitch"
                previewLabel: I18n.language !== "" ? I18n.text("flow.preview.switch") : ""
                previewChecked: Shell.failurePreview
                onSecondaryTriggered: Shell.training.saveDraft()
                onPreviewToggled: Shell.setFailurePreview(on)
                onPrimaryTriggered: {
                    if (Shell.failurePreview) {
                        Shell.setFailurePreview(false)
                    } else if (Shell.training.canCancel) {
                        Shell.training.cancelSelected()
                    } else if (Shell.training.canSubmitTraining) {
                        Shell.saveTrainingWorkflow("sovits_train")
                    }
                }
            }

            FailureBar {
                visible: Shell.failurePreview
                text: I18n.language !== "" ? I18n.text("flow.fail.training") : ""
                actionLabel: I18n.homeClose
                onActionTriggered: Shell.setFailurePreview(false)
            }

            FailureBar {
                visible: !Shell.failurePreview && Shell.training.errorLabel !== ""
                text: Shell.training.errorLabel
            }

            PipelineRow {
                currentIndex: 2
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceLg

                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.horizontalStretchFactor: 1
                    spacing: Shell.theme.spaceMd

                    PanelCard {
                        glassRecompute: pageScroll.contentItem.contentY  // qmllint disable missing-property
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        title: (I18n.language !== "" ? I18n.text("training.settings") : "")

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd

                            Text {
                                text: (I18n.language !== "" ? I18n.text("training.group_project") : "")
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                            }
                            Text {
                                text: Shell.training.projectName
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontSubtitle
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                                Layout.fillWidth: true
                            }
                            Text {
                                text: Shell.training.annotationText
                                visible: Shell.training.annotationText !== ""
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }

                            GridLayout {
                                Layout.fillWidth: true
                                columns: 2
                                columnSpacing: Shell.theme.spaceXl
                                rowSpacing: Shell.theme.spaceMd
                                SelectField {
                                    label: (I18n.language !== "" ? I18n.text("training.speaker") : "")
                                    comboObjectName: "trainSpeakerCombo"
                                    model: Shell.training.speakerLabels
                                    currentIndex: Shell.training.speakerIndex
                                    enabled: Shell.training.speakerLabels.length > 1
                                    onActivated: function (index) {
                                        Shell.training.selectSpeaker(index)
                                    }
                                }
                                Field {
                                    label: (I18n.language !== "" ? I18n.text("training.version") : "")
                                    value: Shell.training.versionLabel
                                }
                                Field {
                                    label: (I18n.language !== "" ? I18n.text("training.group_tasks") : "")
                                    value: Shell.training.tasks.count
                                }
                            }

                            Rectangle {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 1
                                color: Shell.theme.border
                            }

                            Text {
                                text: (I18n.language !== "" ? I18n.text("training.group_draft") : "")
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Text {
                                    text: (I18n.language !== "" ? I18n.text("training.draft_audio_dir") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontCaption
                                    font.weight: Font.Medium
                                    Layout.preferredWidth: 90
                                }
                                FxTextField {
                                    id: audioDirField
                                    Layout.fillWidth: true
                                    onTextEdited: Shell.training.setDraftField(0, text)
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Text {
                                    text: (I18n.language !== "" ? I18n.text("training.draft_list_path") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontCaption
                                    font.weight: Font.Medium
                                    Layout.preferredWidth: 90
                                }
                                FxTextField {
                                    id: listPathField
                                    Layout.fillWidth: true
                                    onTextEdited: Shell.training.setDraftField(1, text)
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Text {
                                    text: (I18n.language !== "" ? I18n.text("training.draft_experiment") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontCaption
                                    font.weight: Font.Medium
                                    Layout.preferredWidth: 90
                                }
                                FxTextField {
                                    id: experimentField
                                    Layout.fillWidth: true
                                    onTextEdited: Shell.training.setDraftField(2, text)
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Rectangle {
                                    implicitWidth: annotationLabel.implicitWidth + 24
                                    implicitHeight: 30
                                    radius: Shell.theme.radiusPill
                                    color: Shell.training.annotationReady
                                           ? Shell.theme.tint : Shell.theme.surface
                                    border.width: 1
                                    border.color: Shell.training.annotationReady
                                                  ? Shell.theme.accent : Shell.theme.border
                                    Text {
                                        id: annotationLabel
                                        anchors.centerIn: parent
                                        text: (I18n.language !== "" ? I18n.text("training.draft_annotation") : "")
                                        color: Shell.training.annotationReady
                                               ? Shell.theme.accentText : Shell.theme.text
                                        font.pixelSize: Shell.theme.fontCaption
                                        font.weight: Font.Medium
                                    }
                                    TapHandler {
                                        onTapped: Shell.training.setAnnotationReady(
                                                      !Shell.training.annotationReady)
                                    }
                                }
                                Item { Layout.fillWidth: true }
                            }
                            Rectangle {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 1
                                color: Shell.theme.border
                            }

                            Text {
                                text: (I18n.language !== "" ? I18n.text("training.group_device") : "")
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Text {
                                    text: Shell.training.deviceText !== ""
                                           ? Shell.training.deviceText
                                           : (I18n.language !== "" ? I18n.text("training.device_unknown") : "")
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontCaption
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("training.device_refresh") : "")
                                    enabled: Shell.training.hasSession && !Shell.training.busy
                                    onActivated: Shell.training.refreshDevice()
                                }
                            }
                            Text {
                                visible: Shell.training.gateText !== ""
                                text: Shell.training.gateText
                                color: Shell.theme.failure
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("training.submit_sovits") : "")
                                    enabled: Shell.training.canSubmitTraining
                                    onActivated: Shell.saveTrainingWorkflow("sovits_train")
                                }
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("training.submit_gpt") : "")
                                    enabled: Shell.training.canSubmitTraining
                                    onActivated: Shell.saveTrainingWorkflow("gpt_train")
                                }
                                Item { Layout.fillWidth: true }
                            }
                        }
                    }

                    // ---- 训练参数（train.draft.get 的 profile；类型校验在服务侧）----
                    PanelCard {
                        glassRecompute: pageScroll.contentItem.contentY  // qmllint disable missing-property
                        Layout.fillWidth: true
                        title: (I18n.language !== "" ? I18n.text("training.profile.title") : "")
                        subtitle: Shell.training.profileVersion

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd

                            Repeater {
                                model: Shell.training.profile
                                delegate: RowLayout {
                                    required property int index
                                    required property string fieldKey
                                    required property string fieldLabel
                                    required property string fieldValue
                                    required property int fieldKind
                                    required property bool fromDefaults
                                    Layout.fillWidth: true
                                    spacing: Shell.theme.spaceSm

                                    Text {
                                        text: fieldLabel
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: Shell.theme.fontCaption
                                        font.weight: Font.Medium
                                        Layout.preferredWidth: 150
                                        elide: Text.ElideRight
                                    }
                                    // kind 3 = 布尔：用可点的胶囊切换，不用原生 CheckBox
                                    Rectangle {
                                        visible: fieldKind === 3
                                        implicitWidth: boolLabel.implicitWidth + 24
                                        implicitHeight: 30
                                        radius: Shell.theme.radiusPill
                                        color: fieldValue === "1"
                                               ? Shell.theme.tint : Shell.theme.surfaceAlt
                                        border.width: 1
                                        border.color: fieldValue === "1"
                                                      ? Shell.theme.accent : Shell.theme.border
                                        Text {
                                            id: boolLabel
                                            anchors.centerIn: parent
                                            text: fieldValue === "1"
                                                  ? (I18n.language !== "" ? I18n.text("common.on") : "")
                                                  : (I18n.language !== "" ? I18n.text("common.off") : "")
                                            color: fieldValue === "1"
                                                   ? Shell.theme.accentText : Shell.theme.text
                                            font.pixelSize: Shell.theme.fontCaption
                                        }
                                        TapHandler {
                                            acceptedButtons: Qt.LeftButton
                                            onTapped: Shell.training.toggleProfile(index)
                                        }
                                    }
                                    FxTextField {
                                        visible: fieldKind !== 3
                                        Layout.fillWidth: true
                                        text: fieldValue
                                        onTextEdited: Shell.training.setProfileText(index, text)
                                    }
                                    Text {
                                        visible: fromDefaults
                                        text: (I18n.language !== "" ? I18n.text("training.profile.default_tag") : "")
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: Shell.theme.fontMicro
                                    }
                                }
                            }

                            Text {
                                text: (I18n.language !== "" ? I18n.text("training.profile.defaults_note") : "")
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }
                            Text {
                                visible: Shell.training.profileBatchHint !== ""
                                text: Shell.training.profileBatchHint
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Item { Layout.fillWidth: true }
                                FxButton {
                                    objectName: "profileRevertButton"
                                    label: (I18n.language !== "" ? I18n.text("training.profile.revert") : "")
                                    enabled: Shell.training.profileDirty
                                    onActivated: Shell.training.revertProfile()
                                }
                                FxButton {
                                    objectName: "profileSaveButton"
                                    label: (I18n.language !== "" ? I18n.text("training.profile.save") : "")
                                    enabled: Shell.training.canSaveProfile
                                    onActivated: Shell.training.saveProfile()
                                }
                            }
                        }
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.horizontalStretchFactor: 1
                    spacing: Shell.theme.spaceMd

                    PanelCard {
                        glassRecompute: pageScroll.contentItem.contentY  // qmllint disable missing-property
                        Layout.fillWidth: true
                        title: (I18n.language !== "" ? I18n.text("training.task_title") : "")
                        statusText: Shell.training.selectedTaskStatus
                        statusColor: Shell.training.selectedTaskActive
                                     ? Shell.theme.stageSelected : Shell.theme.textSecondary

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Text {
                                    text: Shell.training.selectedTaskProgressLabel
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontDisplay
                                    font.weight: Font.DemiBold
                                }
                                Item { Layout.fillWidth: true }
                                Text {
                                    text: Shell.training.canCancel
                                           ? (I18n.language !== "" ? I18n.text("training.task_running") : "")
                                           : (I18n.language !== "" ? I18n.text("training.task_idle") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 4
                                Repeater {
                                    model: 16
                                    delegate: Rectangle {
                                        required property int index
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: 8
                                        radius: 4
                                        color: index < Shell.training.selectedTaskSegments
                                               ? Shell.theme.accent : Shell.theme.surfaceAlt
                                    }
                                }
                            }

                            GridLayout {
                                Layout.fillWidth: true
                                columns: 4
                                columnSpacing: Shell.theme.spaceXl
                                rowSpacing: Shell.theme.spaceMd
                                Metric {
                                    label: (I18n.language !== "" ? I18n.text("training.group_tasks") : "")
                                    value: Shell.training.tasks.count
                                }
                                Metric {
                                    label: (I18n.language !== "" ? I18n.text("training.group_loss") : "")
                                    value: Shell.training.lossText !== ""
                                           ? Shell.training.lossText : "—"
                                }
                                Metric {
                                    label: (I18n.language !== "" ? I18n.text("training.version") : "")
                                    value: Shell.training.versionLabel !== ""
                                           ? Shell.training.versionLabel : "—"
                                }
                                Metric {
                                    label: (I18n.language !== "" ? I18n.text("training.group_device") : "")
                                    value: Shell.training.deviceText !== ""
                                           ? Shell.training.deviceText : "—"
                                }
                            }

                            Text {
                                text: (I18n.language !== "" ? I18n.text("training.group_tasks") : "")
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                            }
                            ListView {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 96
                                Layout.minimumHeight: 96
                                clip: true
                                spacing: 2
                                model: Shell.training.tasks
                                delegate: Rectangle {
                                    required property int index
                                    required property string kindLabel
                                    required property string statusLabel
                                    required property string progressLabel
                                    required property bool active
                                    width: ListView.view.width
                                    height: 28
                                    radius: Shell.theme.radiusSm
                                    color: index === Shell.training.selectedTask
                                           ? Shell.theme.tint : "transparent"
                                    TapHandler { onTapped: Shell.training.selectTask(index) }
                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 6
                                        anchors.rightMargin: 6
                                        spacing: 8
                                        Text {
                                            text: kindLabel
                                            color: Shell.theme.text
                                            font.pixelSize: Shell.theme.fontMicro
                                            elide: Text.ElideRight
                                            Layout.fillWidth: true
                                        }
                                        Text {
                                            text: statusLabel
                                            color: active ? Shell.theme.accent
                                                          : Shell.theme.textSecondary
                                            font.pixelSize: Shell.theme.fontMicro
                                        }
                                        Text {
                                            text: progressLabel
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: Shell.theme.fontMicro
                                        }
                                    }
                                }
                            }
                            Text {
                                visible: Shell.training.tasks.count === 0
                                text: (I18n.language !== "" ? I18n.text("training.task_empty") : "")
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                            }

                            Rectangle {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 1
                                color: Shell.theme.border
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Text {
                                    text: (I18n.language !== "" ? I18n.text("training.group_loss") : "")
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontCaption
                                    font.weight: Font.DemiBold
                                }
                                Repeater {
                                    model: Shell.training.loss.names
                                    delegate: RowLayout {
                                        required property int index
                                        required property string modelData
                                        spacing: 5
                                        Rectangle {
                                            Layout.preferredWidth: 7
                                            Layout.preferredHeight: 7
                                            radius: 3.5
                                            color: index === 0 ? Shell.theme.accent
                                                   : index === 1 ? Shell.theme.info : Shell.theme.warning
                                        }
                                        Text {
                                            text: modelData
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: Shell.theme.fontMicro
                                        }
                                    }
                                }
                                Text {
                                    text: Shell.training.lossText
                                    visible: Shell.training.lossText !== ""
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                }
                                Item { Layout.fillWidth: true }
                            }

                            LossChartItem {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 170
                                visible: Shell.training.loss.count > 0
                                series: Shell.training.loss.series
                                colors: [Shell.theme.accent, Shell.theme.info, Shell.theme.warning]
                                lineColor: Shell.theme.accent
                                fillColor: Shell.theme.accent
                            }

                            // 无损失序列时不要留一块空画布：给明确空态，高度与图一致。
                            Text {
                                visible: Shell.training.loss.count === 0
                                text: I18n.language !== "" ? I18n.text("training.loss_empty") : ""
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontCaption
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                                Layout.fillWidth: true
                                Layout.preferredHeight: 170
                            }

                            Text {
                                text: (I18n.language !== "" ? I18n.text("training.group_events") : "")
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                            }
                            Text {
                                text: Shell.training.eventText
                                visible: Shell.training.eventText !== ""
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WrapAnywhere
                                Layout.fillWidth: true
                                Layout.preferredHeight: 48
                            }

                            // ---- 任务详情（task.detail：日志只回路径，尾部由 C++ 读）----
                            Rectangle {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 1
                                color: Shell.theme.border
                            }
                            I18nText {
                                catalogKey: "training.detail.title"
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                            }
                            GridLayout {
                                Layout.fillWidth: true
                                columns: 2
                                columnSpacing: Shell.theme.spaceXl
                                rowSpacing: Shell.theme.spaceXs
                                Field {
                                    label: (I18n.language !== "" ? I18n.text("training.detail.current") : "")
                                    value: Shell.training.detailCurrentFile !== ""
                                           ? Shell.training.detailCurrentFile : "—"
                                }
                                Field {
                                    label: (I18n.language !== "" ? I18n.text("training.detail.stats") : "")
                                    value: Shell.training.detailStats !== ""
                                           ? Shell.training.detailStats : "—"
                                }
                            }
                            Text {
                                visible: Shell.training.detailError !== ""
                                text: Shell.training.detailError
                                color: Shell.theme.failure
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }
                            ListView {
                                id: detailLog
                                Layout.fillWidth: true
                                Layout.preferredHeight: 110
                                Layout.minimumHeight: 110
                                Layout.maximumHeight: 110
                                clip: true
                                model: Shell.training.detailLogTail
                                ScrollBar.vertical: VScrollBar { compact: true }
                                delegate: Text {
                                    required property string modelData
                                    width: detailLog.width
                                    text: modelData
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                FxButton {
                                    objectName: "trainingRetryButton"
                                    label: (I18n.language !== "" ? I18n.text("training.retry") : "")
                                    enabled: Shell.training.canRetry && !Shell.training.busy
                                    onActivated: Shell.training.retrySelected()
                                }
                                FxButton {
                                    objectName: "trainingResumeButton"
                                    label: (I18n.language !== "" ? I18n.text("training.resume") : "")
                                    enabled: Shell.training.canResume && !Shell.training.busy
                                    onActivated: Shell.training.resumeSelected()
                                }
                                Item { Layout.fillWidth: true }
                            }
                            // V4 GPT FP16 风险确认（服务只回码，字由目录出；无模态框）
                            Rectangle {
                                visible: Shell.training.confirmRequired
                                Layout.fillWidth: true
                                implicitHeight: confirmRow.implicitHeight + 2 * Shell.theme.spaceMd
                                radius: Shell.theme.radiusMd
                                color: Shell.theme.warningBadgeBg
                                border.width: 1
                                border.color: Shell.theme.accentPressed
                                RowLayout {
                                    id: confirmRow
                                    anchors.fill: parent
                                    anchors.margins: Shell.theme.spaceMd
                                    spacing: Shell.theme.spaceMd
                                    Text {
                                        text: Shell.training.confirmText
                                        color: Shell.theme.warningBadgeText
                                        font.pixelSize: Shell.theme.fontCaption
                                        wrapMode: Text.WordWrap
                                        Layout.fillWidth: true
                                    }
                                    FxButton {
                                        objectName: "trainingConfirmAccept"
                                        label: (I18n.language !== "" ? I18n.text("training.confirm.accept") : "")
                                        onActivated: Shell.training.acceptConfirm()
                                    }
                                    FxButton {
                                        objectName: "trainingConfirmBack"
                                        label: (I18n.language !== "" ? I18n.text("training.confirm.back") : "")
                                        onActivated: Shell.training.dismissConfirm()
                                    }
                                }
                            }
                        }
                    }

                    PanelCard {
                        glassRecompute: pageScroll.contentItem.contentY  // qmllint disable missing-property
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        title: (I18n.language !== "" ? I18n.text("training.recent_audio") : "")

                        ListView {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.minimumHeight: 126
                            clip: true
                            spacing: 2
                            model: Shell.audio.model
                            delegate: RowLayout {
                                required property int index
                                required property string label
                                required property string secondaryText
                                required property bool hasAudio
                                width: ListView.view.width
                                height: 30
                                spacing: Shell.theme.spaceSm
                                Rectangle {
                                    Layout.preferredWidth: 6
                                    Layout.preferredHeight: 6
                                    radius: 3
                                    color: hasAudio ? Shell.theme.success : Shell.theme.warning
                                }
                                Text {
                                    text: label
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                    Layout.fillWidth: true
                                }
                                Text {
                                    text: secondaryText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                }
                            }
                        }
                        Text {
                            visible: Shell.audio.model.empty
                            text: I18n.audioEmpty
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontMicro
                            Layout.fillWidth: true
                        }
                    }
                }
            }
        }
    }

    Connections {
        target: Shell.training
        function onDraftLoaded() {
            audioDirField.text = Shell.training.draftAudioDir
            listPathField.text = Shell.training.draftListPath
            experimentField.text = Shell.training.draftExperiment
        }
    }
}
