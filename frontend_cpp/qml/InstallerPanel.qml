// 组件安装器面板（2026-11-04）：原 installer_gui.py 的同窗版。
//
// 左：组件选择（依赖闭包 + 预计下载量 + 无清单标记）；右：环境检查 / 源探测 /
// 下载修复 / 全量校验 + 进度 + 输出尾巴。所有子进程都是服务侧无窗口 CLI，
// 这里只显示进度与日志尾读，不打开任何外部窗口。
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic
import Vocalis 1.0

Item {
    id: panel

    function text(key) {
        return I18n.language !== "" ? I18n.text(key) : ""
    }

    GridLayout {
        anchors.fill: parent
        columns: panel.width < 940 ? 1 : 2
        columnSpacing: Shell.theme.spaceLg
        rowSpacing: Shell.theme.spaceLg

        // ---------------- 左：组件选择 ----------------
        ColumnLayout {
            Layout.preferredWidth: panel.width < 940 ? -1 : 360
            Layout.maximumWidth: panel.width < 940 ? Infinity : 380
            Layout.fillWidth: true
            Layout.preferredHeight: panel.width < 940 ? 430 : -1
            Layout.fillHeight: panel.width >= 940
            spacing: Shell.theme.spaceSm

            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Text {
                    Layout.fillWidth: true
                    text: panel.text("tools.installer.components")
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontBody
                    font.weight: Font.DemiBold
                }
                FxButton {
                    label: panel.text("tools.installer.select_all")
                    compact: true
                    onActivated: Shell.installer.setAll(true)
                }
                FxButton {
                    label: panel.text("tools.installer.select_none")
                    compact: true
                    onActivated: Shell.installer.setAll(false)
                }
            }

            // 预设：`tools.installer.components` 一直回 presets 但没人消费（旧安装器
            // 顶部那排按钮）。按下即套用，勾选结果仍由服务端闭包校正。
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                visible: Shell.installer.presetNames.length > 0
                Text {
                    text: panel.text("tools.installer.preset.title")
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                }
                Repeater {
                    model: Shell.installer.presetNames
                    FxButton {
                        required property string modelData
                        objectName: "installerPreset" + modelData
                        label: panel.text("tools.installer.preset." + modelData)
                        compact: true
                        enabled: !Shell.installer.busy
                        onActivated: Shell.installer.applyPreset(modelData)
                    }
                }
                Item { Layout.fillWidth: true }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                color: Shell.theme.surfaceAlt
                radius: Shell.theme.radiusMd

                ListView {
                    id: componentList
                    objectName: "installerComponents"
                    anchors.fill: parent
                    anchors.margins: 6
                    clip: true
                    spacing: 2
                    model: Shell.installer.components
                    delegate: RowLayout {
                        required property int index
                        required property string nameLabel
                        required property string bytesLabel
                        required property bool requested
                        required property bool hasReceipt
                        width: componentList.width
                        spacing: Shell.theme.spaceSm
                        FxSwitch {
                            checked: requested
                            accessibleName: nameLabel
                            onToggled: function (on) { Shell.installer.toggleComponent(index, on) }
                        }
                        Text {
                            Layout.preferredWidth: 120
                            text: nameLabel
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontCaption
                        }
                        Text {
                            Layout.fillWidth: true
                            text: hasReceipt ? bytesLabel : panel.text("tools.installer.no_receipt")
                            color: hasReceipt ? Shell.theme.textSecondary : Shell.theme.warning
                            font.pixelSize: Shell.theme.fontMicro
                            elide: Text.ElideRight
                        }
                    }
                }
            }

            Text {
                Layout.fillWidth: true
                text: Shell.installer.totalBytes !== ""
                      ? panel.text("tools.installer.total") + " " + Shell.installer.totalBytes
                      : panel.text("tools.installer.total") + " —"
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
            }
            Text {
                visible: Shell.installer.addedNotes.length > 0
                Layout.fillWidth: true
                text: panel.text("tools.installer.added") + " "
                      + Shell.installer.addedNotes.join(", ")
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                wrapMode: Text.WordWrap
            }
            Text {
                Layout.fillWidth: true
                text: panel.text("tools.installer.note")
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                wrapMode: Text.WordWrap
            }
        }

        // ---------------- 右：操作与输出 ----------------
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: Shell.theme.spaceSm

            Flow {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                FxButton {
                    objectName: "installerCheck"
                    label: panel.text("tools.installer.check")
                    enabled: !Shell.installer.busy
                    onActivated: Shell.installer.checkEnv()
                }
                FxButton {
                    objectName: "installerProbe"
                    label: panel.text("tools.installer.probe")
                    enabled: !Shell.installer.busy
                    onActivated: Shell.installer.startProbe()
                }
                FxButton {
                    objectName: "installerInstall"
                    label: panel.text("tools.installer.install")
                    mode: 3
                    enabled: !Shell.installer.busy
                    onActivated: Shell.installer.startInstall(Shell.installer.useProbe)
                }
                FxButton {
                    objectName: "installerVerify"
                    label: panel.text("tools.installer.verify")
                    enabled: !Shell.installer.busy
                    onActivated: Shell.installer.runVerify()
                }
                FxButton {
                    objectName: "installerCancel"
                    label: panel.text("tools.migration.cancel")
                    enabled: Shell.installer.busy
                    onActivated: Shell.installer.cancel()
                }
                Item { Layout.fillWidth: true }
                Text {
                    visible: Shell.installer.pacConfigured
                    text: panel.text("tools.installer.pac")
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                }
            }

            // Preserve the existing source-selection option; navigation is owned by Settings.
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Text {
                    text: panel.text("tools.installer.use_probe")
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontCaption
                }
                FxSwitch {
                    objectName: "installerUseProbe"
                    checked: Shell.installer.useProbe
                    enabled: !Shell.installer.busy
                    accessibleName: panel.text("tools.installer.use_probe")
                    onToggled: function (on) { Shell.installer.useProbe = on }
                }
                Item { Layout.fillWidth: true }
            }

            // 环境声明 radio（任务 D · M3）：可选值、文案、声明→通道映射都来自
            // 服务侧 installer_contracts，QML 只做选择，不自造默认值。
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                visible: Shell.installer.declarationLabels.length > 0
                Text {
                    text: panel.text("tools.installer.declaration")
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                }
                OptionSwitcher {
                    Layout.fillWidth: true
                    count: Math.max(1, Shell.installer.declarationLabels.length)
                    labels: Shell.installer.declarationLabels
                    currentIndex: Shell.installer.declaredIndex
                    onActivated: function (index) { Shell.installer.setDeclaredIndex(index) }
                }
            }

            // 源集合表（tools.installer.report.*）：载入最近报告 → 排序 → 二次确认写盘。
            // 报告原文留在服务侧，面板只显示状态、路径与候选集合数。
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Text {
                    text: panel.text("tools.installer.sources")
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontBody
                    font.weight: Font.DemiBold
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Shell.theme.spaceSm
                    FxButton {
                        objectName: "installerSourcesLoad"
                        label: panel.text("tools.installer.sources.load")
                        compact: true
                        onActivated: Shell.installer.loadSourceReport()
                    }
                    FxButton {
                        objectName: "installerSourcesWrite"
                        label: panel.text("tools.installer.sources.write")
                        compact: true
                        enabled: Shell.installer.sourceSetCount > 0
                        onActivated: Shell.installer.writeSourceSelection(false)
                    }
                    FxButton {
                        objectName: "installerSourcesConfirm"
                        label: panel.text("tools.installer.sources.confirm")
                        compact: true
                        visible: Shell.installer.sourceNeedsConfirm
                        onActivated: Shell.installer.writeSourceSelection(true)
                    }
                    Item { Layout.fillWidth: true }
                }
                Text {
                    Layout.fillWidth: true
                    text: Shell.installer.sourceStatus
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.WordWrap
                }
                Text {
                    Layout.fillWidth: true
                    visible: Shell.installer.sourceReportPath !== ""
                    text: Shell.installer.sourceReportPath
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    elide: Text.ElideMiddle
                }
            }

            Text {
                visible: Shell.installer.errorLabel !== ""
                Layout.fillWidth: true
                text: Shell.installer.errorLabel
                color: Shell.theme.failure
                font.pixelSize: Shell.theme.fontMicro
                wrapMode: Text.WordWrap
            }

            // 不画假进度条：安装器的输出没有稳定分母，只报「在跑 + 已输出多少行」。
            Text {
                visible: Shell.installer.busy
                Layout.fillWidth: true
                text: panel.text("tools.installer.running") + " · " + Shell.installer.logLines
                color: Shell.theme.accent
                font.pixelSize: Shell.theme.fontMicro
            }

            // 环境检查结果
            ListView {
                visible: Shell.installer.envLines.length > 0
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(120, Shell.installer.envLines.length * 18)
                clip: true
                model: Shell.installer.envLines
                delegate: Text {
                    required property string modelData
                    width: ListView.view.width
                    text: modelData
                    color: modelData.indexOf("[ok]") === 0
                           ? Shell.theme.success : Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    elide: Text.ElideRight
                }
            }

            // 探测 / 校验结果
            ListView {
                visible: Shell.installer.probeLines.length > 0 || Shell.installer.verifyLines.length > 0
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(96, (Shell.installer.probeLines.length
                                                      + Shell.installer.verifyLines.length) * 18)
                clip: true
                model: Shell.installer.probeLines.concat(Shell.installer.verifyLines)
                delegate: Text {
                    required property string modelData
                    width: ListView.view.width
                    text: modelData
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    elide: Text.ElideRight
                }
            }

            Text {
                Layout.fillWidth: true
                text: panel.text("tools.installer.log")
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
            }
            ScrollView {
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                TextArea {
                    objectName: "installerLog"
                    readOnly: true
                    text: Shell.installer.logText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: TextArea.WrapAnywhere
                    background: null
                }
            }
            Text {
                visible: Shell.installer.logText === ""
                Layout.fillWidth: true
                text: panel.text("tools.installer.log_empty")
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
            }
        }
    }

    Component.onCompleted: {
        if (!Shell.installer.loaded) Shell.installer.reload()
    }
}
