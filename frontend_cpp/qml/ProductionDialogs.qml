// 陆战逐槽工作台（M6）：分组 / 槽位表 / 台词编辑 / 台词表往返。
//
// 数据唯一入口是 `page.controller`（LandController）：分组、行、计数、页码、空态与状态
// 文案全部由 C++ 出字，QML 只做绑定与动作转发（docs/frontend_qml.md §3 零 JS）。
// 台词表两处确认（覆盖 / 采用差异）走控制器状态，QML 不记文件 SHA。
//
// 本文件的模态弹窗统一用 FxDialog 外壳
//（遮罩 + 圆角卡 + 标题/说明/内容/动作四区），业务绑定、objectName、按钮 enabled
// 与 onActivated 逻辑保持原样。FileDialog 不是弹窗外壳，原样保留。
import QtQuick
import QtQuick.Controls.Basic
// qmllint disable import
// Qt 6.7.3 的 qmltypes 把 FileDialog 同时登记在 QtQuick.Dialogs 与 QtQuick.Controls，
// 该行会被判 ambiguous type；运行时无碍（同 PageTools / PageHome 的写法）。
import QtQuick.Dialogs
// qmllint enable import
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: page
    required property var controller
    property alias saveLyrics: saveLyricsDialog
    property alias openLyrics: openLyricsDialog
    property alias importAudio: audioDialog
    property alias copyAudio: copySourceDialog
    property alias namePreset: namePresetDialog
    property alias scope: scopePopup

    Popup {
        id: scopePopup
        objectName: "landProductionScopePopup"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(420, parent.width - 32)
        padding: Shell.theme.spaceLg
        modal: true
        dim: true
        focus: true
        closePolicy: page.controller.landScopeConfirmed && !page.controller.landScopeSaving
                     ? Popup.CloseOnEscape : Popup.NoAutoClose
        onAboutToShow: {
            crewCheck.checked = page.controller.landProductionGroups.includes("crew")
            radioCheck.checked = page.controller.landProductionGroups.includes("radio")
        }
        Connections {
            target: page.controller
            function onLandScopeSaved() { scopePopup.close() }
        }
        Overlay.modal: Rectangle { color: "#30382c23" }
        background: Rectangle { radius: Shell.theme.radiusLg; color: Shell.theme.surface; border.color: Shell.theme.border }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            Text {
                text: qsTr("选择要制作的内容")
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
            }
            component ScopeCheck: CheckBox {
                palette.highlight: Shell.theme.accent
                palette.text: Shell.theme.text
                font.pixelSize: Shell.theme.fontBody
                enabled: !page.controller.landScopeSaving
            }
            ScopeCheck { id: crewCheck; objectName: "landScopeCrew"; text: qsTr("车组") }
            ScopeCheck { id: radioCheck; objectName: "landScopeRadio"; text: qsTr("无线电") }
            Text {
                visible: text.length > 0
                Layout.fillWidth: true
                text: page.controller.errorLabel
                color: Shell.theme.failure
                wrapMode: Text.Wrap
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                FxButton {
                    label: qsTr("取消")
                    enabled: !page.controller.landScopeSaving
                    onActivated: {
                        scopePopup.close()
                        if (!page.controller.landScopeConfirmed) Shell.showProjectOverview()
                    }
                }
                PrimaryButton {
                    objectName: "landScopeConfirm"
                    label: qsTr("确认")
                    enabled: (crewCheck.checked || radioCheck.checked) && !page.controller.landScopeSaving
                             && !page.controller.selectionLocked
                    onActivated: page.controller.saveLandProductionScope(crewCheck.checked, radioCheck.checked)
                }
            }
        }
    }

    function removeKillEffect(itemId) {
        removeKill.targetSlot = page.controller.airManualTarget(itemId)
        if (!removeKill.targetSlot.item_id) return
        removeKill.itemId = itemId
        removeKill.project = Shell.client.openedPath
        removeKill.language = controller.language
        removeKill.open()
    }

    FxDialog {
        id: removeKill
        property var targetSlot
        property string itemId
        property string project
        property string language
        width: Math.min(400, page.width - 24)
        danger: true
        onEscapePressed: removeKill.close()
        title: "移除 " + removeKill.itemId + ".wav？"
        description: "已导出的 WAV 会保留。如需从打包中移除，请移出对应的正式成品。"
        actions: [
            FxButton {
                label: "取消"
                onActivated: removeKill.close()
            },
            FxButton {
                objectName: removeKill.opened ? "airKillRemoveConfirm" : ""
                label: "移除"
                onActivated: {
                    if (removeKill.project === Shell.client.openedPath && removeKill.language === page.controller.language)
                        page.controller.removeKillEffect(removeKill.itemId, removeKill.targetSlot)
                    removeKill.close()
                }
            }
        ]
    }

    function openSelectedSlotAudio() {
        openSlotAudio(page.controller.selectedItemId)
    }

    function openSlotAudio(itemId) {
        if (page.controller.category === "air") {
            audioDialog.targetSlot = page.controller.airManualTarget(itemId)
            if (!audioDialog.targetSlot.item_id) return
        }
        audioDialog.boundItemId = itemId
        audioDialog.boundLanguage = page.controller.language
        audioDialog.boundProjectPath = Shell.client.openedPath
        audioDialog.open()
    }

    FxDialog {
        id: namePresetDialog
        objectName: "lyricsPresetNameDialog"
        width: Math.min(400, page.width - 24)
        closePolicy: page.controller.lyricsBusy ? Popup.NoAutoClose : Popup.CloseOnEscape
        title: I18n.text("workbench.lyrics.preset_name")
        description: I18n.text("workbench.lyrics.copy_hint")
        onOpened: {
            presetName.text = page.controller.beginLyricsPreset()
            presetName.forceActiveFocus()
            presetName.selectAll()
        }
        Connections {
            target: page.controller
            function onLyricsPresetAccepted() { namePresetDialog.close() }
        }
        FxTextField {
            id: presetName
            objectName: "lyricsPresetName"
            Layout.fillWidth: true
            Accessible.name: I18n.text("workbench.lyrics.preset_name")
            enabled: !page.controller.lyricsBusy
            onTextEdited: page.controller.clearLyricsPresetError()
            onAccepted: if (savePreset.enabled) savePreset.activated()
        }
        Text {
            Layout.fillWidth: true
            objectName: "lyricsPresetError"
            text: page.controller.textSaveError || page.controller.lyricsPresetError
            visible: text.length > 0
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Shell.theme.failure
        }
        actions: [
            FxButton {
                objectName: "lyricsPresetCancel"
                label: I18n.text("land.lyrics.cancel")
                enabled: !page.controller.lyricsBusy
                onActivated: namePresetDialog.close()
            },
            PrimaryButton {
                id: savePreset
                objectName: "lyricsPresetSave"
                label: I18n.text("workbench.lyrics.preset_save")
                enabled: presetName.enabled && !page.controller.textSaveError
                onActivated: {
                    page.controller.saveLyricsPreset(presetName.text)
                }
            }
        ]
    }

    FxDialog {
        id: replaceAirAudio
        objectName: "airDropReplaceDialog"
        visible: page.controller.airDropConfirmVisible
        width: Math.min(420, page.width - 24)
        closePolicy: Popup.CloseOnEscape
        danger: true
        title: I18n.text("air.drop.replace_title")
        description: page.controller.selectedFilename + "\n" + I18n.text("air.drop.replace_hint")
        onOpened: cancelDrop.forceActiveFocus()
        onEscapePressed: page.controller.finishAirDrop(false)
        onClosed: page.controller.finishAirDrop(false)
        actions: [
            FxButton {
                id: cancelDrop
                label: I18n.text("land.lyrics.cancel")
                onActivated: page.controller.finishAirDrop(false)
            },
            PrimaryButton {
                objectName: "airDropReplaceConfirm"
                label: I18n.text("author.confirm.overwrite.accept")
                onActivated: page.controller.finishAirDrop(true)
            }
        ]
    }

    FileDialog {
        id: saveLyricsDialog
        title: I18n.language !== "" ? I18n.text("land.lyrics.save") + "  " + page.controller.lyricsExportName : ""
        nameFilters: [I18n.language !== "" ? I18n.text("land.lyrics.filter") : ""]
        fileMode: FileDialog.SaveFile
        selectedFile: Shell.urlForPath(page.controller.lyricsExportPath)
        onAccepted: page.controller.exportLyrics(selectedFile)
    }

    FileDialog {
        id: openLyricsDialog
        title: I18n.language !== "" ? I18n.text("land.lyrics.open") : ""
        nameFilters: [I18n.language !== "" ? I18n.text("land.lyrics.filter") : ""]
        fileMode: FileDialog.OpenFile
        onAccepted: page.controller.previewLyrics(selectedFile)
    }

    FileDialog {
        id: audioDialog
        property var targetSlot: ({})
        property string boundItemId: ""
        property string boundProjectPath: ""
        property string boundLanguage: ""
        title: I18n.language !== "" ? I18n.text("land.audio.import") : ""
        nameFilters: [I18n.language !== "" ? I18n.text("land.audio.filter") : ""]
        fileMode: FileDialog.OpenFile
        onAccepted: {
            if (boundItemId && boundProjectPath === Shell.client.openedPath && boundLanguage === page.controller.language) {
                if (page.controller.category === "air") {
                    if (page.controller.toolsWorkflow || boundItemId === page.controller.selectedItemId)
                        page.controller.dropAirRow(boundItemId, selectedFile, targetSlot)
                } else if (page.controller.toolsWorkflow) {
                    page.controller.dropLandRow(boundItemId, selectedFile)
                } else if (boundItemId === page.controller.selectedItemId) {
                    page.controller.importAudio(selectedFile)
                }
            }
            boundItemId = ""
            targetSlot = ({})
        }
        onRejected: {
            boundItemId = ""
            targetSlot = ({})
        }
    }

    // 覆盖确认：目标已存在时控制器只回文件名与 SHA，确认后才写。
    FxDialog {
        id: overwriteDialog
        objectName: "landLyricsOverwriteDialog"
        visible: page.controller.lyricsConfirmVisible
        width: 460
        closePolicy: Popup.CloseOnEscape
        danger: true
        title: I18n.language !== "" ? I18n.text("land.lyrics.confirm_title") : ""
        description: page.controller.lyricsConfirmText
        onClosed: if (page.controller.lyricsConfirmVisible) page.controller.cancelLyrics()
        actions: [
            FxButton {
                label: I18n.language !== "" ? I18n.text("land.lyrics.cancel") : ""
                onActivated: page.controller.cancelLyrics()
            },
            PrimaryButton {
                objectName: "landLyricsOverwriteConfirm"
                label: I18n.language !== "" ? I18n.text("land.lyrics.confirm_overwrite_action") : ""
                onActivated: page.controller.confirmLyricsOverwrite()
            }
        ]
    }

    // 采用确认：显示差异槽数；采用时把预览时的文件 SHA 带回服务。
    FxDialog {
        id: adoptDialog
        objectName: "landLyricsAdoptDialog"
        visible: page.controller.lyricsPreviewVisible
        width: 460
        closePolicy: Popup.CloseOnEscape
        danger: true
        title: I18n.language !== "" ? I18n.text("land.lyrics.adopt_title") : ""
        description: page.controller.lyricsPreviewText
        onClosed: if (page.controller.lyricsPreviewVisible) page.controller.cancelLyrics()
        actions: [
            FxButton {
                label: I18n.language !== "" ? I18n.text("land.lyrics.cancel") : ""
                onActivated: page.controller.cancelLyrics()
            },
            PrimaryButton {
                objectName: "landLyricsAdoptConfirm"
                label: I18n.language !== "" ? I18n.text("land.lyrics.adopt_action") : ""
                enabled: page.controller.canAdoptLyrics
                onActivated: page.controller.adoptLyrics()
            }
        ]
    }

    // 只记住明确确认过的此项警告，不影响生成或其他覆盖确认。
    FxDialog {
        id: regenerateDialog
        objectName: "landRegenerateDialog"
        visible: page.controller.generateConfirmVisible
        width: 460
        danger: true
        closePolicy: page.controller.generateConfirmSaving ? Popup.NoAutoClose : Popup.CloseOnEscape
        title: I18n.language !== "" ? I18n.text("land.audio.confirm_title") : ""
        description: I18n.language !== "" ? I18n.text("land.audio.confirm_text") : ""
        onAboutToShow: rememberRegenerate.checked = false
        onClosed: page.controller.cancelGenerate()
        Text {
            Layout.fillWidth: true
            visible: text.length > 0
            text: page.controller.generateConfirmError
            textFormat: Text.PlainText
            color: Shell.theme.failure
            font.pixelSize: Shell.theme.fontCaption
            wrapMode: Text.WordWrap
        }
        CheckBox {
            id: rememberRegenerate
            objectName: "landRegenerateRemember"
            Layout.fillWidth: true
            text: I18n.text("land.audio.confirm_remember")
            checked: false
            enabled: !page.controller.generateConfirmSaving
            padding: 0
            spacing: 8
            indicator: Rectangle {
                implicitWidth: 16
                implicitHeight: 16
                y: (rememberRegenerate.height - height) / 2
                radius: 3
                color: rememberRegenerate.checked ? Shell.theme.accent : Shell.theme.surface
                border.color: rememberRegenerate.activeFocus ? Shell.theme.focusRing : Shell.theme.borderStrong
                border.width: rememberRegenerate.activeFocus ? 2 : 1
                Text {
                    anchors.centerIn: parent
                    text: "✓"
                    visible: rememberRegenerate.checked
                    color: Shell.theme.onAccent
                    font.pixelSize: 12
                }
            }
            contentItem: Text {
                leftPadding: rememberRegenerate.indicator.width + rememberRegenerate.spacing
                text: rememberRegenerate.text
                font.pixelSize: Shell.theme.fontCaption
                color: rememberRegenerate.enabled ? Shell.theme.text : Shell.theme.textDisabled
                wrapMode: Text.Wrap
            }
        }
        actions: [
            FxButton {
                label: I18n.language !== "" ? I18n.text("land.lyrics.cancel") : ""
                enabled: !page.controller.generateConfirmSaving
                onActivated: page.controller.cancelGenerate()
            },
            PrimaryButton {
                objectName: "landRegenerateConfirm"
                label: I18n.language !== "" ? I18n.text("land.audio.confirm_action") : ""
                enabled: !page.controller.generateConfirmSaving
                onActivated: page.controller.confirmGenerate(rememberRegenerate.checked)
            }
        ]
    }

    // 导出覆盖确认：同名目标已存在才弹，确认后覆盖并留备份。
    FxDialog {
        id: exportConfirmDialog
        objectName: "landExportConfirmDialog"
        visible: page.controller.exportConfirmVisible
        width: 460
        danger: true
        closePolicy: Popup.CloseOnEscape
        title: I18n.language !== "" ? I18n.text("land.export.confirm_title") : ""
        description: page.controller.exportConfirmText
        onClosed: if (page.controller.exportConfirmVisible) page.controller.cancelExport()
        actions: [
            FxButton {
                objectName: "landExportCancel"
                label: I18n.language !== "" ? I18n.text("land.lyrics.cancel") : ""
                onActivated: page.controller.cancelExport()
            },
            FxButton {
                objectName: "landExportSkip"
                label: I18n.language !== "" ? I18n.text("land.export.skip_action") : ""
                onActivated: page.controller.skipExistingExports()
            },
            PrimaryButton {
                objectName: "landExportConfirm"
                label: I18n.language !== "" ? I18n.text("land.export.confirm_action") : ""
                onActivated: page.controller.confirmExport()
            }
        ]
    }

    // 复制来源：列出本页其他已就绪槽位；选中即提交复制（服务端再核验音轨字节）。
    FxDialog {
        id: copySourceDialog
        objectName: "landCopySourceDialog"
        backgroundObjectName: "landCopyDialogBg"
        width: 420
        height: 420
        closePolicy: Popup.CloseOnEscape
        title: I18n.language !== "" ? I18n.text("land.audio.copy_title") : ""
        description: I18n.language !== "" ? I18n.text("land.audio.copy_hint") : ""
        ListView {
            objectName: "landCopySourceList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 2
            model: page.controller.copySources

            delegate: Rectangle {
                required property int index
                required property var modelData
                width: ListView.view.width
                height: 32
                radius: Shell.theme.radiusSm
                color: copyHover.hovered ? Shell.theme.tint : "transparent"

                Text {
                    anchors.left: parent.left
                    anchors.leftMargin: 10
                    anchors.right: parent.right
                    anchors.rightMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    text: modelData.filename
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontCaption
                    elide: Text.ElideMiddle
                }
                HoverHandler { id: copyHover }
                MouseArea {
                    anchors.fill: parent
                    onClicked: {
                        page.controller.copyAudio(modelData.item_id)
                        copySourceDialog.close()
                    }
                }
            }
        }
        Text {
            visible: page.controller.copySources.length === 0
            text: I18n.language !== "" ? I18n.text("land.audio.copy_empty") : ""
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            Layout.fillWidth: true
        }
        actions: [
            FxButton {
                label: I18n.language !== "" ? I18n.text("land.lyrics.cancel") : ""
                onActivated: copySourceDialog.close()
            }
        ]
    }

    FxDialog {
        id: allocDialog
        objectName: "landAllocDialog"
        visible: page.controller.allocVisible
        width: Math.min(600, page.width - 24)
        height: Math.min(600, page.height - 12)
        bodySpacing: Shell.theme.spaceSm
        closePolicy: page.controller.allocBusy ? Popup.NoAutoClose : Popup.CloseOnEscape
        title: I18n.language !== "" ? I18n.text("land.alloc.title") : ""
        description: I18n.language !== "" ? I18n.text("land.alloc.hint") : ""
        onClosed: page.controller.closeAllocation()
        RowLayout {
            visible: !page.controller.allocFamilyLocked
            Layout.fillWidth: true
            Layout.fillHeight: false
            spacing: Shell.theme.spaceSm
            FxComboBox {
                objectName: "landAllocFamily"
                Layout.fillWidth: true
                label: page.controller.allocFamilyLabels.length > 0
                           ? (page.controller.allocFamilyIndex >= 0
                                  ? page.controller.allocFamilyLabels[page.controller.allocFamilyIndex]
                                  : (I18n.language !== "" ? I18n.text("land.alloc.family") : ""))
                           : (I18n.language !== "" ? I18n.text("land.alloc.no_families") : "")
                model: page.controller.allocFamilyLabels
                currentIndex: page.controller.allocFamilyIndex
                onActivated: function(index) { page.controller.setAllocFamilyIndex(index) }
            }
            FxComboBox {
                objectName: "landAllocMode"
                Layout.preferredWidth: 240
                label: page.controller.allocModeLabels.length > 0
                           ? page.controller.allocModeLabels[page.controller.allocModeIndex]
                           : ""
                model: page.controller.allocModeLabels
                currentIndex: page.controller.allocModeIndex
                onActivated: function(index) { page.controller.setAllocModeIndex(index) }
            }
        }
        ColumnLayout {
            visible: page.controller.allocFamilyLocked
            Layout.fillWidth: true
            Layout.fillHeight: false
            spacing: 1
            Text {
                Layout.fillWidth: true
                text: page.controller.allocFamilyLabels[page.controller.allocFamilyIndex] || ""
                color: Shell.theme.text
                elide: Text.ElideRight
            }
            RadioButton {
                objectName: "landAllocModeFill"
                text: qsTr("只补空")
                checked: page.controller.allocModeIndex === 0
                onClicked: page.controller.setAllocModeIndex(0)
            }
            RadioButton {
                objectName: "landAllocModeArrange"
                text: qsTr("整组重排（可覆盖）")
                checked: page.controller.allocModeIndex === 1
                onClicked: page.controller.setAllocModeIndex(1)
            }
            RadioButton {
                objectName: "landAllocModeAverage"
                text: qsTr("平均分配（每三个槽位为一块）")
                enabled: page.controller.allocAverageAvailable
                checked: page.controller.allocModeIndex === 2
                onClicked: page.controller.setAllocModeIndex(2)
            }
            Text {
                Layout.fillWidth: true
                visible: text !== ""
                text: page.controller.allocAverageUnavailableReason
                color: Shell.theme.textSecondary
                wrapMode: Text.WordWrap
                font.pixelSize: Shell.theme.fontCaption
            }
        }
        Text {
            text: I18n.language !== "" ? I18n.text("land.alloc.sources") : ""
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontCaption
            font.weight: Font.DemiBold
        }
        // 来源勾选列表
        ListView {
            objectName: "landAllocSourceList"
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(96, contentHeight)
            // 与首页最近列表同因：列布局空间不足会把它压到 0（内容消失）
            Layout.minimumHeight: Math.min(96, contentHeight)
            clip: true
            spacing: 2
            model: page.controller.allocSources

            delegate: Rectangle {
                required property int index
                required property var modelData
                objectName: "landAllocSource:" + modelData.item_id
                width: ListView.view.width
                height: 28
                radius: Shell.theme.radiusSm
                color: sourceHover.hovered ? Shell.theme.surfaceAlt : "transparent"

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 8
                    anchors.rightMargin: 8
                    spacing: Shell.theme.spaceSm
                    Rectangle {
                        implicitWidth: 14
                        implicitHeight: 14
                        radius: 3
                        color: modelData.checked ? Shell.theme.accent : Shell.theme.surface
                        border.width: 1
                        border.color: Shell.theme.border
                        Text {
                            visible: modelData.checked
                            anchors.centerIn: parent
                            text: "✓"
                            color: Shell.theme.accentText
                            font.pixelSize: Shell.theme.fontMicro
                        }
                    }
                    Text {
                        text: modelData.filename
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        elide: Text.ElideMiddle
                        Layout.fillWidth: true
                    }
                }
                HoverHandler { id: sourceHover }
                MouseArea {
                    anchors.fill: parent
                    enabled: modelData.eligible && !page.controller.allocBusy
                    onClicked: page.controller.toggleAllocSource(index)
                }
            }
        }
        // 计划表
        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm
            Text {
                text: I18n.language !== "" ? I18n.text("land.alloc.col_source") : ""
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                Layout.preferredWidth: 180
            }
            Text {
                text: I18n.language !== "" ? I18n.text("land.alloc.col_target") : ""
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                Layout.fillWidth: true
            }
            Text {
                text: I18n.language !== "" ? I18n.text("land.alloc.col_action") : ""
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                Layout.preferredWidth: 110
                horizontalAlignment: Text.AlignRight
            }
        }
        ListView {
            objectName: "landAllocPlanList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 56
            Layout.preferredHeight: 168
            clip: true
            spacing: 2
            model: page.controller.allocPlanRows
            ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }

            delegate: Rectangle {
                required property int index
                required property var modelData
                width: ListView.view.width
                height: 28
                radius: Shell.theme.radiusSm
                color: index % 2 === 1 ? Shell.theme.surfaceAlt : "transparent"

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 8
                    anchors.rightMargin: 8
                    spacing: Shell.theme.spaceSm
                    Text {
                        text: modelData.source
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        elide: Text.ElideMiddle
                        Layout.preferredWidth: 180
                    }
                    Text {
                        text: modelData.target
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        elide: Text.ElideMiddle
                        Layout.fillWidth: true
                    }
                    Text {
                        text: modelData.action
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.preferredWidth: 110
                        horizontalAlignment: Text.AlignRight
                    }
                }
            }
        }
        Text {
            visible: page.controller.allocStatusLabel !== ""
            text: page.controller.allocStatusLabel
            color: page.controller.allocRequiresOverwrite ? Shell.theme.warning
                                                     : Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            wrapMode: Text.WordWrap
            Layout.fillWidth: true
        }
        actions: [
            FxButton {
                objectName: "landAllocClose"
                label: I18n.language !== "" ? I18n.text("land.lyrics.cancel") : ""
                enabled: !page.controller.allocBusy
                onActivated: allocDialog.close()
            },
            PrimaryButton {
                objectName: "landAllocApply"
                label: I18n.language !== "" ? I18n.text("land.alloc.apply") : ""
                enabled: page.controller.allocCanApply
                onActivated: {
                    if (page.controller.allocRequiresOverwrite) {
                        allocationOverwrite.previewToken = page.controller.allocPreviewToken
                        allocationOverwrite.open()
                    } else page.controller.applyAllocation()
                }
            }
        ]
    }

    FxDialog {
        id: allocationOverwrite
        objectName: "landAllocOverwriteConfirm"
        property string previewToken: ""
        width: Math.min(400, page.width - 24)
        closePolicy: Popup.CloseOnEscape
        danger: true
        description: I18n.text("land.alloc.confirm_detail")
        actions: [
            FxButton {
                objectName: "landAllocOverwriteCancel"
                label: I18n.text("common.cancel")
                onActivated: allocationOverwrite.close()
            },
            PrimaryButton {
                objectName: "landAllocOverwriteApply"
                label: I18n.text("land.alloc.confirm_title")
                enabled: page.controller.allocCanApply && allocationOverwrite.previewToken === page.controller.allocPreviewToken
                onActivated: {
                    page.controller.applyAllocation(true, allocationOverwrite.previewToken)
                    allocationOverwrite.close()
                }
            }
        ]
    }

}
