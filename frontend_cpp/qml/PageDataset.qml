// 02 数据集格式化（M5.3）：参考 GUIDE §4.2 的 6:6 结构。
//
// 左 6：数据集格式化（1A/1B/1C 子步骤、产物清单、格式化日志、训练就绪）
// 右 6：格式化设置快照。
// 执行：页头主操作 = task.submit(dataset_all)。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: page

    component SubStep: Rectangle {
        id: sub
        property string badge: ""
        property string labelKey: ""
        property string count: ""
        property bool validated: false
        Layout.fillWidth: true
        implicitHeight: 74
        radius: Shell.theme.radiusMd
        color: Shell.theme.surfaceAlt
        border.width: 0
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: Shell.theme.spaceMd
            spacing: 2
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceXs
                Rectangle {
                    Layout.preferredWidth: 20
                    Layout.preferredHeight: 20
                    radius: 10
                    color: Shell.theme.stageChip
                    Text {
                        anchors.centerIn: parent
                        text: sub.badge
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontMicro
                        font.weight: Font.Bold
                    }
                }
                I18nText {
                    catalogKey: sub.labelKey
                    font.pixelSize: Shell.theme.fontCaption
                    font.weight: Font.DemiBold
                    Layout.fillWidth: true
                }
                Rectangle {
                    Layout.preferredWidth: 7
                    Layout.preferredHeight: 7
                    radius: 3.5
                    color: sub.validated ? Shell.theme.success : Shell.theme.textDisabled
                }
            }
            Text {
                text: sub.count
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
            }
        }
    }

    component ReadyBadge: Rectangle {
        id: badge
        property bool ready: true
        implicitWidth: badgeLabel.implicitWidth + 24
        implicitHeight: 26
        radius: 13
        color: ready ? Shell.theme.success : Shell.theme.failureTint
        border.width: 1
        border.color: ready ? Shell.theme.success : Shell.theme.failureBorder
        Text {
            id: badgeLabel
            anchors.centerIn: parent
            text: I18n.language !== ""
                  ? I18n.text(badge.ready ? "flow.dataset.ready" : "flow.dataset.not_ready") : ""
            color: badge.ready ? Shell.theme.surface : Shell.theme.failure
            font.pixelSize: Shell.theme.fontMicro
            font.weight: Font.DemiBold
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
                kicker: Shell.dataset.projectLabel
                title: I18n.language !== "" ? I18n.text("flow.page.dataset") : ""
                subtitle: Shell.dataset.version
                status: Shell.dataset.taskStatus
                stageText: "02"
                previewVisible: true
                previewObjectName: "datasetPreviewSwitch"
                previewLabel: I18n.language !== "" ? I18n.text("flow.preview.switch") : ""
                previewChecked: Shell.failurePreview
                primaryLabel: I18n.language !== "" ? I18n.text("flow.dataset.run") : ""
                primaryEnabled: Shell.dataset.canFormat
                primaryObjectName: "datasetRunButton"
                onPrimaryTriggered: Shell.failurePreview
                                    ? Shell.setFailurePreview(false)
                                    : Shell.dataset.runFormat()
                onPreviewToggled: Shell.setFailurePreview(on)
            }

            FailureBar {
                visible: Shell.failurePreview
                text: I18n.language !== "" ? I18n.text("flow.fail.dataset") : ""
                actionLabel: I18n.homeClose
                onActionTriggered: Shell.setFailurePreview(false)
            }

            FailureBar {
                visible: !Shell.failurePreview && Shell.dataset.errorLabel !== ""
                text: Shell.dataset.errorLabel
                actionLabel: I18n.homeClose
                onActionTriggered: Shell.dataset.reload()
            }

            PipelineRow {
                currentIndex: 1
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: Shell.theme.spaceLg

                // ---------------- 左 6：格式化 ----------------
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.alignment: Qt.AlignTop
                    Layout.horizontalStretchFactor: 6
                    spacing: Shell.theme.spaceMd

                    PanelCard {
                        glassRecompute: pageScroll.contentItem.contentY  // qmllint disable missing-property
                        Layout.fillWidth: true
                        title: I18n.language !== "" ? I18n.text("flow.dataset.card") : ""
                        subtitle: Shell.dataset.datasetId
                        statusText: Shell.dataset.taskStatus
                        statusColor: Shell.dataset.taskActive
                                     ? Shell.theme.stageSelected
                                     : Shell.dataset.ready ? Shell.theme.success
                                                           : Shell.theme.textSecondary

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                SubStep {
                                    Layout.fillWidth: true
                                    badge: "1A"
                                    labelKey: "flow.dataset.step1a"
                                    count: Shell.dataset.step1aCount
                                    validated: Shell.dataset.step1aValidated
                                }
                                SubStep {
                                    Layout.fillWidth: true
                                    badge: "1B"
                                    labelKey: "flow.dataset.step1b"
                                    count: Shell.dataset.step1bCount
                                    validated: Shell.dataset.step1bValidated
                                }
                                SubStep {
                                    Layout.fillWidth: true
                                    badge: "1C"
                                    labelKey: "flow.dataset.step1c"
                                    count: Shell.dataset.step1cCount
                                    validated: Shell.dataset.step1cValidated
                                }
                            }

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text {
                                    text: Shell.dataset.mainValue
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontDisplay
                                    font.weight: Font.DemiBold
                                }
                                Text {
                                    text: Shell.dataset.metaLabel
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontCaption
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
                                        color: index < Shell.dataset.taskSegments
                                               ? (Shell.failurePreview && index === 6
                                                  ? Shell.theme.failure : Shell.theme.success)
                                               : Shell.theme.surfaceAlt
                                    }
                                }
                            }

                            // ---- 产物清单 ----
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceXs
                                I18nText {
                                    catalogKey: "flow.dataset.artifacts"
                                    font.pixelSize: Shell.theme.fontCaption
                                    font.weight: Font.DemiBold
                                }
                                Repeater {
                                    model: Shell.dataset.artifacts
                                    delegate: RowLayout {
                                        required property string nameLabel
                                        required property string countLabel
                                        required property string sizeLabel
                                        Layout.fillWidth: true
                                        spacing: Shell.theme.spaceSm
                                        Text {
                                            text: nameLabel
                                            color: Shell.theme.text
                                            font.pixelSize: Shell.theme.fontMicro
                                            elide: Text.ElideMiddle
                                            Layout.fillWidth: true
                                        }
                                        Text {
                                            text: countLabel
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: Shell.theme.fontMicro
                                            Layout.preferredWidth: 48
                                            horizontalAlignment: Text.AlignRight
                                        }
                                        Text {
                                            text: sizeLabel
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: Shell.theme.fontMicro
                                            Layout.preferredWidth: 64
                                            horizontalAlignment: Text.AlignRight
                                        }
                                    }
                                }
                                I18nText {
                                    visible: Shell.dataset.artifacts.count === 0
                                    catalogKey: "flow.dataset.no_artifacts"
                                    font.pixelSize: Shell.theme.fontMicro
                                    color: Shell.theme.textSecondary
                                }
                            }

                            // ---- 格式化日志（内部滚动 86）----
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceXs
                                I18nText {
                                    catalogKey: "flow.dataset.log"
                                    font.pixelSize: Shell.theme.fontCaption
                                    font.weight: Font.DemiBold
                                }
                                ListView {
                                    id: logList
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 86
                                    Layout.minimumHeight: 86
                                    Layout.maximumHeight: 86
                                    clip: true
                                    model: Shell.dataset.logLines
                                    ScrollBar.vertical: VScrollBar { compact: true }
                                    delegate: Text {
                                        required property string modelData
                                        width: logList.width
                                        text: modelData
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: Shell.theme.fontMicro
                                        elide: Text.ElideRight
                                    }
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Text {
                                    text: Shell.dataset.datasetPathLabel
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideMiddle
                                    Layout.fillWidth: true
                                }
                                FxButton {
                                    objectName: "datasetOpenDirButton"
                                    label: I18n.language !== ""
                                           ? I18n.text("flow.dataset.open_dir") : ""
                                    enabled: Shell.dataset.datasetPath !== ""
                                    onActivated: Shell.openLocalPath(Shell.dataset.datasetPath)
                                }
                                ReadyBadge {
                                    ready: !Shell.failurePreview && Shell.dataset.ready
                                }
                            }
                        }
                    }

                    NextStepBar {
                        Layout.fillWidth: true
                        stageText: "03"
                        titleKey: "flow.stage.training"
                        onActivated: Shell.fx.requestPage(3)
                    }
                }

                // ---------------- 右 6：设置快照 + 数据质量 ----------------
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.alignment: Qt.AlignTop
                    Layout.horizontalStretchFactor: 6
                    spacing: Shell.theme.spaceMd

                    PanelCard {
                        glassRecompute: pageScroll.contentItem.contentY  // qmllint disable missing-property
                        Layout.fillWidth: true
                        title: I18n.language !== "" ? I18n.text("flow.dataset.settings") : ""
                        subtitle: I18n.language !== "" ? I18n.text("flow.dataset.settings_sub") : ""

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd
                            GridLayout {
                                Layout.fillWidth: true
                                columns: 2
                                columnSpacing: Shell.theme.spaceXl
                                rowSpacing: Shell.theme.spaceMd
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 2
                                    I18nText {
                                        catalogKey: "flow.field.version"
                                        font.pixelSize: Shell.theme.fontCaption
                                        color: Shell.theme.textSecondary
                                    }
                                    Text {
                                        text: Shell.dataset.version
                                        color: Shell.theme.text
                                        font.pixelSize: Shell.theme.fontBody
                                        font.weight: Font.Medium
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 2
                                    I18nText {
                                        catalogKey: "flow.field.dataset"
                                        font.pixelSize: Shell.theme.fontCaption
                                        color: Shell.theme.textSecondary
                                    }
                                    Text {
                                        text: Shell.dataset.datasetId
                                        color: Shell.theme.text
                                        font.pixelSize: Shell.theme.fontBody
                                        font.weight: Font.Medium
                                        elide: Text.ElideMiddle
                                        Layout.fillWidth: true
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 2
                                    I18nText {
                                        catalogKey: "flow.field.annotation"
                                        font.pixelSize: Shell.theme.fontCaption
                                        color: Shell.theme.textSecondary
                                    }
                                    Text {
                                        text: Shell.training.annotationText !== ""
                                              ? Shell.training.annotationText : "—"
                                        color: Shell.theme.text
                                        font.pixelSize: Shell.theme.fontBody
                                        font.weight: Font.Medium
                                        elide: Text.ElideRight
                                        Layout.fillWidth: true
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 2
                                    I18nText {
                                        catalogKey: "flow.field.device"
                                        font.pixelSize: Shell.theme.fontCaption
                                        color: Shell.theme.textSecondary
                                    }
                                    Text {
                                        text: Shell.training.deviceText !== ""
                                              ? Shell.training.deviceText : "—"
                                        color: Shell.theme.text
                                        font.pixelSize: Shell.theme.fontBody
                                        font.weight: Font.Medium
                                        elide: Text.ElideRight
                                        Layout.fillWidth: true
                                    }
                                }
                            }
                        }
                    }

                }
            }
        }
    }
}
