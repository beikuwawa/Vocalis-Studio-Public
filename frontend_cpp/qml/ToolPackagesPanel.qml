// 工具包管理面板：左注册表 / 右选中项动作。
//
// 左：注册表（工具 / 版本 / 状态 / 原因）；右：选中项动作 + 版本 + 安装记录。
// ZIP 检查与安装在 viewMode=1 的检查卡里（拖放或文件选择）。
// 页头（标题/说明/刷新/关闭）与底部动作条在 SettingsComponentsPage 的五页签管理器里，
// 本面板只负责「工具管理」页签的两栏内容；控制器与 IPC 原样保留。
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import Vocalis 1.0

Item {
    id: panel
    readonly property bool hasOpenSubdialog: installConfirm.opened || uninstallConfirm.opened || zipDialog.visible
    function closeDialogs() {
        if (installConfirm.opened) installConfirm.close()
        if (uninstallConfirm.opened) uninstallConfirm.close()
        if (zipDialog.visible) zipDialog.close()
    }

    function text(key) {
        return I18n.language !== "" ? I18n.text(key) : ""
    }

    // 拖放非 zip 时的就地提示（不动控制器的 errorLabel，避免污染服务错误面）。
    property string dropError: ""

    property bool installFlow: false

    function inspectArchive(url) {
        panel.installFlow = false
        panel.dropError = ""
        if (!Shell.packages.isZipFile(url)) {
            panel.dropError = panel.text("tools.packages.drop_zip_only")
            return
        }
        Shell.packages.inspect(url)
    }
    function startInstall(force) {
        panel.installFlow = true
        Shell.packages.install(force)
    }
    function openArchivePicker() {
        panel.installFlow = false
        zipDialog.open()
    }
    function showInspection() {
        panel.viewMode = 1
    }

    FileDialog {
        id: zipDialog
        title: panel.text("tools.packages.pick_zip")
        nameFilters: [panel.text("tools.packages.zip_filter")]
        onAccepted: panel.inspectArchive(selectedFile)
    }

    // 安装与卸载都先确认：两者都会写 `tool/` 树，误点一次就得重新拉组件。
    Popup {
        id: installConfirm
        objectName: "packagesInstallConfirm"
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: 420
        closePolicy: Popup.CloseOnEscape
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            Text {
                text: panel.text("tools.packages.install_confirm_title")
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
            }
            Text {
                text: Shell.packages.inspectionTool + " " + Shell.packages.inspectionVersion
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                Layout.fillWidth: true
                elide: Text.ElideRight
            }
            Text {
                text: Shell.packages.inspectionPlatform + " · " + Shell.packages.inspectionSize
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                Layout.fillWidth: true
                elide: Text.ElideRight
            }
            Text {
                text: Shell.packages.inspectionContents
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                textFormat: Text.PlainText
            }
            Text {
                text: Shell.packages.inspectionAsr
                visible: text !== ""
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                textFormat: Text.PlainText
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Item { Layout.fillWidth: true }
                FxButton {
                    objectName: "packagesInstallCancel"
                    label: panel.text("tools.packages.confirm_cancel")
                    onActivated: installConfirm.close()
                }
                PrimaryButton {
                    objectName: "packagesInstallConfirmButton"
                    label: panel.text("tools.packages.install")
                    onActivated: {
                        installConfirm.close()
                        panel.startInstall(false)
                    }
                }
            }
        }
    }

    Popup {
        id: uninstallConfirm
        objectName: "packagesUninstallConfirm"
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: 420
        closePolicy: Popup.CloseOnEscape
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            Text {
                text: panel.text("tools.packages.uninstall_confirm_title")
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
            }
            Text {
                text: Shell.packages.selectedTool + " " + Shell.packages.selectedVersion
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                Layout.fillWidth: true
                elide: Text.ElideRight
            }
            Text {
                text: panel.text("tools.packages.uninstall_confirm_body")
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Item { Layout.fillWidth: true }
                FxButton {
                    objectName: "packagesUninstallCancel"
                    label: panel.text("tools.packages.confirm_cancel")
                    onActivated: uninstallConfirm.close()
                }
                PrimaryButton {
                    objectName: "packagesUninstallConfirmButton"
                    label: panel.text("tools.packages.uninstall")
                    onActivated: {
                        uninstallConfirm.close()
                        Shell.packages.uninstall()
                    }
                }
            }
        }
    }

    // One retained instance serves both views
    property int viewMode: 0 // 0: registered tools, 1: ZIP inspection / installation
    signal installRequested()

    component Note: Text {
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        color: Shell.theme.textSecondary; font.pixelSize: 12
    }

    // 状态 chip
    component Chip: Rectangle {
        property string label: ""
        implicitWidth: chipText.implicitWidth + 18
        implicitHeight: 24
        radius: 12
        color: Shell.theme.surfaceAlt
        border.width: 1
        border.color: Shell.theme.border
        Text {
            id: chipText
            anchors.centerIn: parent
            text: parent.label
            textFormat: Text.PlainText
            color: Shell.theme.accentText
            font.pixelSize: Shell.theme.fontMicro
        }
    }

    RowLayout {
        id: body
        anchors.fill: parent
        spacing: Shell.theme.spaceMd

        // 左：已登记工具
        FxCard {
            id: registeredCard
            objectName: "packagesRegisteredCard"
            visible: panel.viewMode === 0
            Layout.preferredWidth: Math.max(220, Math.min(348, body.width * 0.42))
            Layout.fillHeight: true
            bodyFill: true
            title: panel.text("tools.integrated.registered")
            meta: Shell.packages.summary
            ListView {
                id: toolsList
                objectName: "packagesList"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: 6
                model: Shell.packages.tools
                delegate: Rectangle {
                    id: registeredTool
                    required property int index
                    required property string toolId
                    required property bool enabledLabel
                    required property string activeVersion
                    required property string versionsLabel
                    required property string reasonLabel
                    required property var versionNotes
                    readonly property bool selected: Shell.packages.selected === index
                    width: toolsList.width
                    implicitHeight: rowColumn.implicitHeight + 20
                    radius: 8
                    color: selected ? Shell.theme.tint : "transparent"
                    border.width: selected ? 1 : 0
                    border.color: Shell.theme.borderStrong
                    Rectangle {
                        visible: registeredTool.selected
                        anchors.left: parent.left
                        anchors.verticalCenter: parent.verticalCenter
                        width: 3
                        height: Math.max(18, parent.height - 18)
                        radius: 2
                        color: Shell.theme.accent
                    }
                    ColumnLayout {
                        id: rowColumn
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.leftMargin: 14
                        anchors.rightMargin: 10
                        spacing: 3
                        Text {
                            Layout.fillWidth: true
                            text: registeredTool.toolId
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: 15
                            font.weight: Font.DemiBold
                            elide: Text.ElideRight
                        }
                        Text {
                            Layout.fillWidth: true
                            readonly property string base: registeredTool.activeVersion !== ""
                                ? registeredTool.activeVersion + " · "
                                  + (registeredTool.enabledLabel ? panel.text("tools.state.enabled") : panel.text("tools.state.disabled"))
                                : (registeredTool.versionNotes && registeredTool.versionNotes.length
                                   ? registeredTool.versionNotes.join(" · ")
                                   : (registeredTool.versionsLabel || registeredTool.reasonLabel))
                            text: base
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontMicro
                            elide: Text.ElideRight
                        }
                    }
                    MouseArea {
                        anchors.fill: parent
                        enabled: !Shell.packages.busy
                        cursorShape: Qt.PointingHandCursor
                        onClicked: Shell.packages.select(registeredTool.index)
                    }
                    Keys.onReturnPressed: Shell.packages.select(registeredTool.index)
                }
                Text {
                    anchors.centerIn: parent
                    width: Math.max(0, parent.width - 24)
                    visible: Shell.packages.tools.count === 0
                    text: panel.text("tools.packages.empty")
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 12
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }
            }
            // 空登记只是「注册表为空」，不代表本机没有安装组件（原有口径）
            Note {
                Layout.fillWidth: true
                visible: Shell.packages.tools.count === 0
                text: panel.text("tools.integrated.empty_note")
                horizontalAlignment: Text.AlignHCenter
                font.pixelSize: Shell.theme.fontMicro
            }
        }

        // 右：详情 / 版本 / 安装记录（或 ZIP 检查）
        ScrollView {
            id: detailsScroll
            objectName: "settingsToolsScroll"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ScrollBar.vertical: VScrollBar { compact: true }

            ColumnLayout {
                width: Math.max(0, detailsScroll.availableWidth - 4)
                spacing: Shell.theme.spaceMd

                // 选中工具详情
                FxCard {
                    objectName: "packagesDetailCard"
                    visible: panel.viewMode === 0
                    title: Shell.packages.selectedTool !== ""
                           ? Shell.packages.selectedTool
                           : panel.text("tools.packages.pick")
                    meta: Shell.packages.selectedTool !== ""
                          ? (Shell.packages.selectedEnabled ? panel.text("tools.state.enabled") : panel.text("tools.state.disabled"))
                          : ""
                    Flow {
                        Layout.fillWidth: true
                        spacing: 8
                        visible: Shell.packages.selectedTool !== ""
                        Chip { visible: Shell.packages.selectedEnabled; label: panel.text("tools.state.enabled") }
                        Chip { visible: !Shell.packages.selectedEnabled; label: panel.text("tools.state.disabled") }
                    }
                    Note { visible: Shell.packages.errorLabel !== ""; text: Shell.packages.errorLabel; color: Shell.theme.failure }
                    Note { visible: panel.dropError !== ""; text: panel.dropError; color: Shell.theme.failure }
                    Note { visible: Shell.packages.inUse; text: panel.text("tools.packages.busy_hint"); color: Shell.theme.warning }
                    Note { visible: Shell.packages.selectedTool === ""; text: panel.text("tools.integrated.inspect_note") }
                    FxComboBox {
                        id: versionCombo
                        objectName: "packagesVersion"
                        visible: Shell.packages.versions.length > 0
                        Layout.fillWidth: true
                        model: visible ? Shell.packages.versions : []
                        label: currentIndex >= 0 && currentIndex < model.length ? model[currentIndex] : ""
                        currentIndex: visible ? Shell.packages.versionIndex : -1
                        onActivated: function(index) { Shell.packages.versionIndex = index }
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 8
                        FxButton {
                            objectName: "packagesActivate"
                            label: panel.text("tools.packages.activate")
                            enabled: Shell.packages.selectedTool !== "" && !Shell.packages.busy && !Shell.packages.inUse
                            onActivated: Shell.packages.activate()
                        }
                        FxButton {
                            objectName: "packagesToggleEnabled"
                            label: panel.text(Shell.packages.selectedEnabled ? "tools.packages.disable" : "tools.packages.enable")
                            enabled: Shell.packages.selectedTool !== "" && !Shell.packages.busy && !Shell.packages.inUse
                            onActivated: Shell.packages.setSelectedEnabled(!Shell.packages.selectedEnabled)
                        }
                        FxButton {
                            objectName: "packagesUninstall"
                            label: panel.text("tools.packages.uninstall")
                            enabled: Shell.packages.selectedTool !== "" && !Shell.packages.busy && !Shell.packages.inUse
                            onActivated: uninstallConfirm.open()
                        }
                    }
                    FxBanner {
                        Layout.fillWidth: true
                        visible: Shell.packages.conflictDetected
                        text: panel.text("tools.packages.conflict_hint")
                        tone: "warn"
                    }
                    Note {
                        Layout.fillWidth: true
                        visible: Shell.packages.conflictDetected
                        text: Shell.packages.conflictVersions.join(" · ")
                    }
                    FxButton {
                        objectName: "packagesForce"
                        visible: Shell.packages.conflictDetected
                        label: panel.text("tools.packages.force")
                        enabled: !Shell.packages.busy && !Shell.packages.inUse
                        onActivated: panel.startInstall(true)
                    }
                    Note {
                        Layout.fillWidth: true
                        visible: Shell.packages.selectedTool !== ""
                        text: Shell.packages.summary
                    }
                }

                // 版本
                FxCard {
                    objectName: "packagesVersionsCard"
                    visible: panel.viewMode === 0
                    title: panel.text("tools.packages.version")
                    meta: String(Shell.packages.versions.length)
                    Repeater {
                        model: Shell.packages.versions
                        delegate: Rectangle {
                            id: versionRow
                            required property int index
                            required property string modelData
                            Layout.fillWidth: true
                            implicitHeight: 46
                            radius: 8
                            color: index === Shell.packages.versionIndex ? Shell.theme.tint : Shell.theme.surfaceAlt
                            border.width: index === Shell.packages.versionIndex ? 1 : 0
                            border.color: Shell.theme.borderStrong
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 14
                                anchors.rightMargin: 8
                                spacing: 10
                                Text {
                                    Layout.fillWidth: true
                                    text: versionRow.modelData
                                    textFormat: Text.PlainText
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontCaption
                                    font.family: "Consolas"
                                    elide: Text.ElideRight
                                }
                                FxButton {
                                    compact: true
                                    label: panel.text("tools.packages.activate")
                                    enabled: !Shell.packages.busy && !Shell.packages.inUse
                                    onActivated: {
                                        Shell.packages.versionIndex = versionRow.index
                                        Shell.packages.activate()
                                    }
                                }
                            }
                        }
                    }
                    Note {
                        Layout.fillWidth: true
                        visible: Shell.packages.versions.length === 0
                        text: panel.text("tools.packages.pick")
                    }
                }

                // 安装记录
                FxCard {
                    objectName: "packagesJournalsCard"
                    visible: panel.viewMode === 0
                    title: panel.text("tools.packages.journals")
                    meta: String(Shell.packages.journals.count)
                    Note {
                        Layout.fillWidth: true
                        visible: Shell.packages.journals.count === 0
                        text: panel.text("tools.packages.no_journals")
                    }
                    Repeater {
                        model: Shell.packages.journals
                        delegate: RowLayout {
                            id: journalRow
                            required property int index
                            required property string transactionId
                            required property string stateLabel
                            required property string errorLabel
                            Layout.fillWidth: true
                            spacing: 10
                            Text {
                                Layout.fillWidth: true
                                text: journalRow.transactionId
                                textFormat: Text.PlainText
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontMicro
                                font.family: "Consolas"
                                elide: Text.ElideMiddle
                            }
                            Text {
                                text: journalRow.stateLabel
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                            }
                            FxButton {
                                objectName: "packagesRecover" + journalRow.index
                                compact: true
                                visible: journalRow.stateLabel !== "done" && journalRow.stateLabel !== "complete"
                                label: panel.text("tools.packages.recover")
                                enabled: !Shell.packages.busy && !Shell.packages.inUse
                                onActivated: Shell.packages.recover(journalRow.transactionId)
                            }
                            Text {
                                Layout.fillWidth: true
                                visible: journalRow.errorLabel !== ""
                                text: journalRow.errorLabel
                                textFormat: Text.PlainText
                                color: Shell.theme.failure
                                font.pixelSize: Shell.theme.fontMicro
                                elide: Text.ElideRight
                            }
                        }
                    }
                    Note {
                        Layout.fillWidth: true
                        visible: Shell.packages.inUse
                        text: panel.text("tools.packages.installing")
                    }
                }

                // ZIP 检查 / 安装（viewMode=1）
                FxCard {
                    objectName: "packagesInspectionCard"
                    visible: panel.viewMode === 1
                    title: panel.text("tools.packages.inspect")
                    Rectangle {
                        Layout.fillWidth: true; implicitHeight: 218
                        radius: 11
                        color: dropZone.containsDrag ? Shell.theme.tint : Shell.theme.surfaceAlt
                        border.width: dropZone.containsDrag ? 2 : 1
                        border.color: dropZone.containsDrag ? Shell.theme.accent : Shell.theme.borderStrong
                        DropArea {
                            id: dropZone
                            objectName: "packagesDropArea"
                            anchors.fill: parent
                            keys: ["text/uri-list"]
                            enabled: panel.viewMode === 1 && !Shell.packages.busy
                            onDropped: function (drop) {
                                if (drop.hasUrls && drop.urls.length > 0) panel.inspectArchive(drop.urls[0])
                            }
                            onEntered: panel.dropError = ""
                        }
                        ColumnLayout {
                            anchors.centerIn: parent; width: parent.width - 32; spacing: 11
                            Text { Layout.alignment: Qt.AlignHCenter; text: "↑"; color: Shell.theme.accentText; font.pixelSize: 30 }
                            Note { text: panel.text("tools.integrated.drop"); font.pixelSize: 16; color: Shell.theme.text; horizontalAlignment: Text.AlignHCenter }
                            FxButton {
                                objectName: "packagesPickZip"
                                Layout.alignment: Qt.AlignHCenter
                                label: panel.text("tools.packages.pick_zip")
                                mode: 3
                                enabled: !Shell.packages.busy
                                onActivated: zipDialog.open()
                            }
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 10
                        visible: Shell.packages.inspected || (Shell.packages.busy && !panel.installFlow)
                        Text {
                            Layout.fillWidth: true
                            text: panel.text("tools.packages.inspect")
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: 17
                            font.weight: Font.DemiBold
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 8
                            visible: Shell.packages.inspected
                            Text {
                                Layout.fillWidth: true
                                text: Shell.packages.inspectionTool + " " + Shell.packages.inspectionVersion
                                textFormat: Text.PlainText
                                color: Shell.theme.text
                                font.pixelSize: 16
                                font.weight: Font.DemiBold
                            }
                            Note { text: Shell.packages.inspectionPlatform + " · " + Shell.packages.inspectionSize }
                            Note { text: Shell.packages.inspectionPublisherLine }
                            Note { text: Shell.packages.inspectionContents }
                            Note { text: Shell.packages.inspectionAsr; visible: text !== "" }
                            Note { text: Shell.packages.inspectionReason; color: Shell.packages.installable ? Shell.theme.success : Shell.theme.failure }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            visible: Shell.packages.busy && !panel.installFlow
                            Note { text: Shell.packages.jobStage || panel.text("tools.integrated.waiting") }
                            FxButton { label: panel.text("tools.migration.cancel"); onActivated: Shell.packages.cancel() }
                        }
                    }
                    FxButton {
                        objectName: "packagesInstall"
                        visible: Shell.packages.inspected
                        label: panel.text("tools.packages.install")
                        mode: 3
                        enabled: Shell.packages.installable && !Shell.packages.busy && !Shell.packages.inUse
                        onActivated: installConfirm.open()
                    }
                }

                FxCard {
                    objectName: "packagesRecordsCard"
                    visible: panel.viewMode === 1 && panel.installFlow
                    title: panel.text("tools.integrated.progress")
                    Note { text: Shell.packages.jobStage || panel.text("tools.integrated.waiting") }
                    Note { visible: text !== ""; text: Shell.packages.jobProgressText }
                    FxProgressBar {
                        objectName: "packagesInstallProgress"
                        Layout.fillWidth: true
                        visible: Shell.packages.busy || (Shell.packages.jobPhase === "done" && Shell.packages.progressDeterminate)
                        from: 0; to: 1; value: Shell.packages.progress; indeterminate: !Shell.packages.progressDeterminate
                    }
                    FxButton { objectName: "packagesCancel"; visible: Shell.packages.busy; label: panel.text("tools.migration.cancel"); onActivated: Shell.packages.cancel() }
                }

                Item { Layout.fillWidth: true; Layout.preferredHeight: 4 }
            }
        }
    }
    // The settings overlay is created before the service handshake.
    readonly property bool canReadPackages: visible && Shell.client.state === "ready"
    onCanReadPackagesChanged: if (canReadPackages && !Shell.packages.loaded) Shell.packages.reload()
}
