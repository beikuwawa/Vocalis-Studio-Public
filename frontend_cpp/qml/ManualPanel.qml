// 手动调整面板（2026-11-04）：原 manual_export_dialog.py 的同窗版。
//
// 左：导出失败清单；右：逐条详情 + 增益/峰值限制 + 试听 + 重新导出。
// 所有分支都在 ManualExportController（Shell.manual），QML 只绑定与调 invokable。
// 两处确认都在本面板内：响度例外条、目标覆盖条——不弹 QMessageBox、不开新窗口。
//
// 布局要点：
// - 顶行摘要 + 刷新按钮独立成整宽头条，摘要 elide 且 minimumWidth 0，按钮固定宽，
//   不再被长摘要挤到右栏、也不再压住摘要。
// - 两栏用 RowLayout：左栏 300–340 固定、右栏 fillWidth；栏内一律用 Layout，
//   栏间不再有任何 anchors 交叉锚定。
// - 左栏固定纵向序：用途/分段 → 错误 → 待处理卡头 → 失败清单卡 → 说明。
// - 右栏固定纵向序：文件名 → 详情 KV → 响度横幅 → 增益+刻度 → 峰值限制 →
//   确认条/进度 → 动作行 → 底部说明；动作行用唯一的 fillHeight 占位压到底部。
// - 所有可 elide / 可换行的 Text 都补 Layout.minimumWidth: 0，否则 Text 的
//   implicitWidth 会把栏的最小宽度顶大，两栏就会互相压住（实拍里的左右重叠根因）。
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic
import Vocalis 1.0

Item {
    id: panel
    readonly property var manual: Shell.manual

    function text(key) {
        return I18n.language !== "" ? I18n.text(key) : ""
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Shell.theme.spaceLg
        spacing: Shell.theme.spaceLg

        // 顶行：摘要（可 elide）+ 刷新
        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm

            Text {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.alignment: Qt.AlignVCenter
                text: Shell.manual.summary
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.NoWrap
                elide: Text.ElideRight
                maximumLineCount: 1
            }
            FxButton {
                objectName: "manualReload"
                label: panel.text("tools.reload")
                Layout.alignment: Qt.AlignVCenter
                enabled: !Shell.manual.busy
                onActivated: Shell.manual.reload()
            }
        }

        // 两栏主体
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            spacing: Shell.theme.spaceLg

            // 左：失败清单
            ColumnLayout {
                id: leftColumn
                Layout.preferredWidth: 320
                Layout.minimumWidth: 300
                Layout.maximumWidth: 340
                Layout.fillHeight: true
                Layout.minimumHeight: 0
                spacing: Shell.theme.spaceSm

                // 双模式（任务 D · M3）：export=失败项重新导出；prepare=调整后进音轨
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    spacing: Shell.theme.spaceSm
                    Text {
                        text: panel.text("tools.manual.purpose")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                    }
                    OptionSwitcher {
                        objectName: "manualPurpose"
                        Layout.fillWidth: true
                        count: 2
                        labels: Shell.manual.purposeLabels
                        currentIndex: Shell.manual.purposeIndex
                        onActivated: function (index) { Shell.manual.setPurpose(index) }
                    }
                    Text {
                        visible: Shell.manual.prepareMode
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: panel.text("tools.manual.prepare.hint")
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        wrapMode: Text.WordWrap
                    }
                }

                Text {
                    visible: Shell.manual.errorLabel !== ""
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: Shell.manual.errorLabel
                    textFormat: Text.PlainText
                    color: Shell.theme.failure
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.WordWrap
                }

                // 稿子（67-manual-*）：待处理清单有卡头（标题 + 计数）
                RowLayout {
                    Layout.fillWidth: true
                    Layout.topMargin: Shell.theme.spaceXs
                    spacing: Shell.theme.spaceSm
                    Text {
                        Layout.alignment: Qt.AlignVCenter
                        text: panel.text("annotation.editor.pending")
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Layout.alignment: Qt.AlignVCenter
                        visible: Shell.manual.count > 0
                        text: Shell.manual.summary
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        horizontalAlignment: Text.AlignRight
                        elide: Text.ElideRight
                        maximumLineCount: 1
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 0
                    color: Shell.theme.surface
                    radius: Shell.theme.radiusMd
                    border.width: 1
                    border.color: Shell.theme.border

                    ListView {
                        id: failureList
                        objectName: "manualList"
                        anchors.fill: parent
                        anchors.margins: Shell.theme.spaceXs
                        clip: true
                        spacing: 2
                        model: Shell.manual.items
                        delegate: Rectangle {
                            required property int index
                            required property string filenameLabel
                            required property string categoryLabel
                            required property string errorLabel
                            required property string durationLabel
                            width: failureList.width
                            height: 52
                            radius: Shell.theme.radiusSm
                            color: Shell.manual.selected === index
                                   ? Shell.theme.hover : "transparent"
                            ColumnLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 8
                                spacing: 1
                                Text {
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    text: filenameLabel
                                    textFormat: Text.PlainText
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontCaption
                                    elide: Text.ElideRight
                                }
                                Text {
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    text: categoryLabel + " · " + errorLabel
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                }
                                Text {
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    visible: durationLabel !== ""
                                    text: durationLabel
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                }
                            }
                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: Shell.manual.select(index)
                            }
                        }
                    }

                    // 空清单提示：放在卡内而不是 ListView 里，避免跟内容项定位纠缠
                    Text {
                        anchors.centerIn: parent
                        width: parent.width - 2 * Shell.theme.spaceMd
                        visible: Shell.manual.items.count === 0
                        text: Shell.manual.summary
                        textFormat: Text.PlainText
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.WordWrap
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                }

                Text {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: panel.text("tools.manual.note")
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.WordWrap
                }
            }

            // 右：当前条目
            ColumnLayout {
                id: rightColumn
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumWidth: 0
                Layout.minimumHeight: 0
                spacing: Shell.theme.spaceSm

                Text {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: Shell.manual.detailFilename !== ""
                          ? Shell.manual.detailFilename
                          : panel.text("tools.manual.pick")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontSubtitle
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                // 稿子（67-manual-ready）：文本 / 失败原因改为 KV 行（左标签、右值）
                RowLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    visible: Shell.manual.detailText !== ""
                    spacing: Shell.theme.spaceSm
                    Text {
                        Layout.preferredWidth: 72
                        text: panel.text("tools.manual.kv.text")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                    }
                    Text {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: Shell.manual.detailText
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        horizontalAlignment: Text.AlignRight
                        wrapMode: Text.NoWrap
                        elide: Text.ElideRight
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    visible: Shell.manual.detailError !== ""
                    spacing: Shell.theme.spaceSm
                    Text {
                        Layout.preferredWidth: 72
                        text: panel.text("tools.manual.kv.reason")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                    }
                    Text {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: Shell.manual.detailError
                        textFormat: Text.PlainText
                        color: Shell.theme.failure
                        font.pixelSize: Shell.theme.fontCaption
                        horizontalAlignment: Text.AlignRight
                        wrapMode: Text.NoWrap
                        elide: Text.ElideRight
                    }
                }
                Text {
                    visible: Shell.manual.settingsText !== ""
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: Shell.manual.settingsText
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    elide: Text.ElideRight
                }

                // 稿子（67-manual-ready）：响度状态横幅（达标/未达标/不可测）
                FxBanner {
                    Layout.fillWidth: true
                    visible: Shell.manual.loudnessStatus !== ""
                    text: Shell.manual.loudnessStatus
                    tone: Shell.manual.canExport ? "info" : "warn"
                }

                // 增益滑条：−18..+18 dB，步进 0.1。自绘（Controls 的 Slider 不进主题）
                RowLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    spacing: Shell.theme.spaceSm
                    Text {
                        Layout.preferredWidth: 64
                        text: panel.text("tools.manual.gain")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                    Item {
                        id: gainTrack
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Layout.preferredHeight: 26
                        readonly property real ratio: Shell.manual.gainRatio

                        Rectangle {
                            anchors.verticalCenter: parent.verticalCenter
                            width: parent.width
                            height: 4
                            radius: 2
                            color: Shell.theme.border
                        }
                        Rectangle {
                            anchors.verticalCenter: parent.verticalCenter
                            width: parent.width * gainTrack.ratio
                            height: 4
                            radius: 2
                            color: Shell.theme.accent
                        }
                        Rectangle {
                            objectName: "manualGainHandle"
                            x: Math.max(0, Math.min(gainTrack.width - width,
                                                    gainTrack.width * gainTrack.ratio - width / 2))
                            anchors.verticalCenter: parent.verticalCenter
                            width: 14
                            height: 14
                            radius: 7
                            color: Shell.theme.surface
                            border.width: 2
                            border.color: Shell.theme.accent
                        }
                        MouseArea {
                            anchors.fill: parent
                            enabled: Shell.manual.detailFilename !== ""
                            cursorShape: Qt.PointingHandCursor
                            onPressed: function (mouse) { Shell.manual.setGainFromRatio(mouse.x / width) }
                            onPositionChanged: function (mouse) {
                                if (pressed) Shell.manual.setGainFromRatio(mouse.x / width)
                            }
                        }
                    }
                    Text {
                        Layout.preferredWidth: 56
                        horizontalAlignment: Text.AlignRight
                        text: Shell.manual.gain.toFixed(1) + " dB"
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                    }
                }

                // 稿子（67-manual-ready）：增益轨道下方 -12 / 0 / +12 刻度
                RowLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    spacing: 0
                    Item { Layout.preferredWidth: 64 + Shell.theme.spaceSm }
                    Text {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: "-12"
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        horizontalAlignment: Text.AlignLeft
                    }
                    Text {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: "0"
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        horizontalAlignment: Text.AlignHCenter
                    }
                    Text {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: "+12"
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        horizontalAlignment: Text.AlignRight
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    spacing: Shell.theme.spaceSm
                    Text {
                        text: panel.text("tools.manual.limiter")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                    FxSwitch {
                        objectName: "manualLimiter"
                        checked: Shell.manual.limiter
                        accessibleName: panel.text("tools.manual.limiter")
                        onToggled: function (on) { Shell.manual.limiter = on }
                    }
                    Item { Layout.fillWidth: true }
                }

                // 唯一的高度占位：把确认条 / 动作行 / 底部说明整组压到右栏底部
                Item {
                    Layout.fillHeight: true
                    Layout.minimumHeight: 0
                }

                // 响度例外确认（同窗）
                Rectangle {
                    visible: Shell.manual.needsException && Shell.manual.previewReady
                    Layout.fillWidth: true
                    Layout.preferredHeight: 44
                    radius: Shell.theme.radiusMd
                    color: Shell.theme.warning

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 10
                        spacing: Shell.theme.spaceSm
                        Text {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            text: panel.text("tools.manual.exception_hint")
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontMicro
                            wrapMode: Text.WordWrap
                        }
                        FxButton {
                            objectName: "manualExceptionConfirm"
                            label: panel.text("tools.manual.exception_accept")
                            onActivated: Shell.manual.confirmException()
                        }
                    }
                }

                // 目标覆盖确认（同窗）
                Rectangle {
                    id: conflictBar
                    objectName: "manualConflictBar"
                    visible: false
                    Layout.fillWidth: true
                    Layout.preferredHeight: 44
                    radius: Shell.theme.radiusMd
                    color: Shell.theme.surfaceAlt
                    property string target: ""

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 10
                        spacing: Shell.theme.spaceSm
                        Text {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            text: panel.text("tools.manual.overwrite_hint")
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontMicro
                            wrapMode: Text.WordWrap
                        }
                        FxButton {
                            objectName: "manualOverwriteConfirm"
                            label: panel.text("tools.manual.overwrite")
                            onActivated: {
                                conflictBar.visible = false
                                Shell.manual.exportStart(Shell.manual.pendingException(), true)
                            }
                        }
                        FxButton {
                            label: panel.text("tools.migration.cancel")
                            onActivated: conflictBar.visible = false
                        }
                    }
                }

                // 进度：只有作业在跑时出现
                Rectangle {
                    visible: Shell.manual.busy
                    Layout.fillWidth: true
                    Layout.preferredHeight: 4
                    radius: 2
                    color: Shell.theme.surfaceAlt
                    Rectangle {
                        width: parent.width * Shell.manual.progress
                        height: parent.height
                        radius: 2
                        color: Shell.theme.accent
                    }
                }
                Text {
                    visible: Shell.manual.jobStage !== ""
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: Shell.manual.jobStage
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    elide: Text.ElideRight
                }
                Text {
                    visible: Shell.manual.jobPhase === "done"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: panel.text("tools.manual.done")
                    textFormat: Text.PlainText
                    color: Shell.theme.success
                    font.pixelSize: Shell.theme.fontMicro
                }
                ListView {
                    visible: Shell.manual.failures.length > 0
                    Layout.fillWidth: true
                    Layout.minimumHeight: 0
                    Layout.preferredHeight: Math.min(72, Shell.manual.failures.length * 18)
                    clip: true
                    model: Shell.manual.failures
                    delegate: Text {
                        required property string modelData
                        width: ListView.view.width
                        text: modelData
                        textFormat: Text.PlainText
                        color: Shell.theme.failure
                        font.pixelSize: Shell.theme.fontMicro
                        elide: Text.ElideRight
                    }
                }

                // 稿子（67-manual-*）：动作区独立成底部条（分隔线在动作正上方）
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: 1
                    color: Shell.theme.border
                }

                RowLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    spacing: Shell.theme.spaceSm
                    Item { Layout.fillWidth: true }
                    FxButton {
                        objectName: "manualPreview"
                        label: panel.text("tools.manual.preview")
                        mode: 3
                        enabled: Shell.manual.detailFilename !== "" && !Shell.manual.busy
                        onActivated: {
                            Shell.manual.previewStart()
                            Shell.manual.player.stop()
                        }
                    }
                    FxButton {
                        objectName: "manualPlay"
                        label: Shell.manual.player.playing
                               ? panel.text("tools.manual.pause")
                               : panel.text("tools.manual.play")
                        enabled: Shell.manual.previewReady
                        onActivated: Shell.manual.player.toggle()
                    }
                    FxButton {
                        objectName: "manualPlaySource"
                        label: panel.text("tools.manual.play_source")
                        compact: true
                        enabled: Shell.manual.sourcePath !== ""
                        onActivated: Shell.manual.playSource()
                    }
                    FxButton {
                        objectName: "manualPlayPreview"
                        label: panel.text("tools.manual.play_preview")
                        compact: true
                        enabled: Shell.manual.previewReady
                        onActivated: Shell.manual.playPreview()
                    }
                    FxButton {
                        objectName: "manualExport"
                        label: Shell.manual.prepareMode
                               ? panel.text("tools.manual.prepare.confirm")
                               : panel.text("tools.manual.export")
                        enabled: Shell.manual.canExport
                        onActivated: Shell.manual.requestExport(Shell.manual.needsException)
                    }
                    FxButton {
                        objectName: "manualCancel"
                        label: panel.text("tools.migration.cancel")
                        enabled: Shell.manual.busy
                        onActivated: Shell.manual.cancel()
                    }
                }

                // 底部说明（动作行之下，均按需出现）
                Text {
                    visible: Shell.manual.previewStateText !== ""
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: Shell.manual.previewStateText
                    textFormat: Text.PlainText
                    color: Shell.manual.needsException ? Shell.theme.warning : Shell.theme.success
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.WordWrap
                }
                // 实测数值（服务在 preview_ready 里就回了，之前只用了响度状态一项）
                Text {
                    visible: Shell.manual.measurementText !== ""
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: Shell.manual.measurementText
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.WordWrap
                }
                // 不可补救项：旧弹窗禁用按钮，之前 remediable 虽被服务回报但没有投影到界面，谁都点得动
                Text {
                    visible: Shell.manual.selected >= 0 && !Shell.manual.selectedRemediable
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: panel.text("tools.manual.not_remediable")
                    textFormat: Text.PlainText
                    color: Shell.theme.failure
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.WordWrap
                }
            }
        }
    }

    Connections {
        target: Shell.manual
        function onTargetConflict(target) {
            conflictBar.target = target
            conflictBar.visible = true
        }
    }

    Component.onCompleted: {
        if (!Shell.manual.loaded) Shell.manual.reload()
    }
}
