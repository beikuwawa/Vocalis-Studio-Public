// 工具枢纽（2026-11-04）：六个遗留 Widgets 工具收敛成主窗口工具台页里的同一块区域。
//
// 硬约束（docs/frontend_qml.md「工具枢纽」）：
// - 六个面板是**同页、同容器、同窗口**里的 StackLayout 子项，任何入口都只改
//   `Shell.tools.toolIndex`，不再起 Python 进程、不开第二个 QWindow；
// - 数据来自六个 C++ 控制器（Shell.clip / Shell.audio / Shell.manual /
//   Shell.packages / Shell.installer / Shell.tools），QML 只绑定已投影的
//   字符串与布尔门，零字符串拼接；
// - 每个面板覆盖 默认/悬停/按下/聚焦/禁用/加载/错误/空 八态；四个长任务域
//   共用 tools_job 作业核，进度与终态走 tools.<域>.state 事件，不留空白页。
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic
// qmllint disable import
import QtQuick.Dialogs
// qmllint enable import
import Vocalis 1.0

Item {
    id: hub
    // Project management can host the original migration panel without tools.
    property bool migrationOnly: false
    Layout.fillWidth: true
    implicitHeight: hubColumn.implicitHeight

    // Historical indices stay stable; standalone audio/manual entries are closed.
    function tabLabel(i) {
        if (I18n.language === "") return ""
        switch (i) {
        case 0: return I18n.text("tools.classic_clip")
        case 1: return I18n.text("tools.classic_audio")
        case 2: return I18n.text("tools.classic_export")
        case 3: return I18n.text("tools.classic_packages")
        case 4: return I18n.text("tools.tab.installer")
        case 5: return I18n.text("tools.tab.migrate")
        }
        return ""
    }

    function text(key) {
        return I18n.language !== "" ? I18n.text(key) : ""
    }

    // 裁剪面板是 StackLayout 第一块，创建早于服务握手；切到这一签时补一次加载。
    Connections {
        target: Shell.tools
        function onToolIndexChanged() {
            if (!hub.migrationOnly && Shell.tools.toolIndex === 0 && !Shell.clip.loaded) Shell.clip.reloadLibrary()
            if (Shell.tools.toolIndex === 3) Shell.openTool("packages")
            if (Shell.tools.toolIndex === 4) Shell.openTool("installer")
        }
    }

    FolderDialog {
        id: migrateSourceDialog
        title: hub.text("components.migrate_pick")
        onAccepted: Shell.tools.migrationChooseSource(selectedFolder)
    }

    ColumnLayout {
        id: hubColumn
        anchors.fill: parent
        spacing: Shell.theme.spaceMd

        // Voice configuration only exposes video clipping. Migration is project-scoped.
        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm
            Repeater {
                model: hub.migrationOnly ? [] : [0]
                NavTab {
                    required property int modelData
                    objectName: "toolHubTab" + modelData
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    label: hub.tabLabel(modelData)
                    selected: Shell.tools.toolIndex === modelData
                    onTriggered: {
                        Shell.tools.selectTool(modelData)
                        Shell.tools.loadTool(modelData)
                    }
                }
            }
        }

        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            // 六签同一个高度：按当前页变高会让页面随切签上下跳（经典工具卡
            // 会在点击过程中移位，走查点空）。裁剪页播放器是严格 16:9 的大画面，
            // 加上下方控制条/时间轴/台词表/导出行需要约 880，故以最密的裁剪页定高；
            // 页面最外层 toolsFlick 按内容撑高并可滚动，不会裁掉经典工具卡。
            Layout.preferredHeight: hub.migrationOnly ? 420 : 880
            currentIndex: hub.migrationOnly ? 5 : 0

            // ================= 0. 视频裁剪 =================
            Item {
                id: clipPanel
                Loader {
                    anchors.fill: parent
                    active: !hub.migrationOnly
                    sourceComponent: ClipToolPanel { }
                }
            }

            // ================= 1. 音频工具台 =================
            Item {
                id: audioPanel
                RowLayout {
                    anchors.fill: parent
                    spacing: Shell.theme.spaceLg

                    ColumnLayout {
                        Layout.preferredWidth: 300
                        Layout.maximumWidth: 300
                        Layout.fillHeight: true
                        spacing: Shell.theme.spaceSm

                        Text {
                            text: I18n.toolsSlots
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontBody
                            font.weight: Font.DemiBold
                        }
                        Text {
                            visible: Shell.audio.truncatedText !== ""
                            text: Shell.audio.truncatedText
                            color: Shell.theme.warning
                            font.pixelSize: Shell.theme.fontMicro
                        }
                        ListView {
                            id: hubToolList
                            objectName: "toolHubSlotList"
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            clip: true
                            spacing: 6
                            model: Shell.audio.model
                            delegate: ListCard {
                                required property int index
                                required property string label
                                required property string secondaryText
                                required property bool hasAudio
                                width: hubToolList.width
                                title: label
                                secondary: secondaryText
                                available: hasAudio
                                selected: Shell.audio.selectedRow === index
                                onActivated: Shell.audio.selectRow(index)
                            }
                            Text {
                                anchors.centerIn: parent
                                visible: Shell.audio.empty
                                text: I18n.toolsEmpty
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontCaption
                            }
                        }
                    }

                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        spacing: Shell.theme.spaceSm

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            color: Shell.theme.surfaceAlt
                            radius: Shell.theme.radiusMd

                            WaveformItem {
                                anchors.fill: parent
                                anchors.margins: 12
                                peaksPath: Shell.audio.peaksPath
                                peaksSha256: Shell.audio.peaksSha256
                                durationMs: Shell.audio.durationMs
                                waveColor: Shell.theme.accent
                                tickColor: Shell.theme.textSecondary
                                baselineColor: Shell.theme.border
                            }
                            MouseArea {
                                objectName: "toolsAudioWaveformSeek"
                                anchors.fill: parent
                                anchors.margins: 12
                                enabled: Shell.audio.hasWaveform
                                cursorShape: Qt.PointingHandCursor
                                onClicked: function (mouse) {
                                    Shell.audio.seekPixel(mouse.x, width)
                                }
                            }
                            Text {
                                anchors.centerIn: parent
                                visible: !Shell.audio.hasWaveform
                                text: I18n.toolsSelectHint
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontCaption
                            }
                        }

                        Text {
                            Layout.fillWidth: true
                            text: hub.text("tools.audio.note")
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontMicro
                            wrapMode: Text.WordWrap
                        }
                    }
                }
            }

            // ================= 2. 手动调整 =================
            Item {
                id: manualPanel
                // Retain the implementation without constructing its standalone entry.
                Loader { anchors.fill: parent; active: false; sourceComponent: ManualPanel { } }
            }

            // ================= 3. 工具包管理 =================
            Item { } // Reserved legacy index; package UI lives only in Settings.

            // ================= 4. 组件安装器 =================
            Item { } // Reserved legacy index; installer UI lives only in Settings.

            // ================= 5. 迁移项目 =================
            Item {
                id: migratePanel
                ColumnLayout {
                    anchors.fill: parent
                    spacing: Shell.theme.spaceSm

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Shell.theme.spaceSm
                        Text {
                            Layout.fillWidth: true
                            text: Shell.tools.migrationSource !== ""
                                  ? Shell.tools.migrationSource
                                  : hub.text("tools.migration.source_missing")
                            color: Shell.tools.migrationSource !== ""
                                   ? Shell.theme.text : Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                            elide: Text.ElideMiddle
                        }
                        FxButton {
                            objectName: "toolHubMigratePick"
                            label: hub.text("tools.migration.pick")
                            enabled: !Shell.tools.migrationRunning
                            onActivated: migrateSourceDialog.open()
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Shell.theme.spaceSm
                        FxButton {
                            objectName: "toolHubMigratePlan"
                            label: hub.text("tools.migration.plan")
                            mode: 3
                            enabled: Shell.tools.migrationSource !== ""
                                     && !Shell.tools.migrationRunning
                            onActivated: Shell.tools.migrationPlan("auto")
                        }
                        FxButton {
                            objectName: "toolHubMigrateExecute"
                            label: hub.text("tools.migration.execute")
                            enabled: Shell.tools.migrationCanExecute
                            onActivated: Shell.tools.migrationExecute()
                        }
                        FxButton {
                            objectName: "toolHubMigrateCancel"
                            label: hub.text("tools.migration.cancel")
                            enabled: Shell.tools.migrationRunning
                            onActivated: Shell.tools.migrationCancel()
                        }
                        Item { Layout.fillWidth: true }
                    }

                    // 进度条：只在 planning/executing 时出现，宽度按 ratio 走。
                    Rectangle {
                        visible: Shell.tools.migrationRunning
                        Layout.fillWidth: true
                        Layout.preferredHeight: 4
                        radius: 2
                        color: Shell.theme.surfaceAlt
                        Rectangle {
                            width: parent.width * Shell.tools.migrationProgress
                            height: parent.height
                            radius: 2
                            color: Shell.theme.accent
                        }
                    }

                    Text {
                        visible: Shell.tools.migrationStage !== ""
                        text: Shell.tools.migrationStage
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                    }

                    Text {
                        visible: Shell.tools.migrationSummaryText !== ""
                        Layout.fillWidth: true
                        text: Shell.tools.migrationSummaryText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        wrapMode: Text.WordWrap
                    }

                    Text {
                        visible: Shell.tools.migrationDestination !== ""
                        Layout.fillWidth: true
                        text: Shell.tools.migrationDestination
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        elide: Text.ElideMiddle
                    }

                    Text {
                        visible: Shell.tools.migrationError !== ""
                        Layout.fillWidth: true
                        text: Shell.tools.migrationError
                        color: Shell.theme.failure
                        font.pixelSize: Shell.theme.fontCaption
                        wrapMode: Text.WordWrap
                    }

                    ListView {
                        objectName: "toolHubMigrateDiagnostics"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        spacing: 2
                        model: Shell.tools.migrationDiagnostics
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
                        text: hub.text("tools.migration.note")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        wrapMode: Text.WordWrap
                    }
                }
            }
        }
    }

    // 安装器面板首次显示时拉一次组件概览（控制器只读，重复调用有 busy 门）。
    Component.onCompleted: {
        if (!Shell.components.loaded) Shell.components.reload()
    }
}
