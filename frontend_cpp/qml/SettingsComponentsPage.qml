// 「设置 · 工具与组件」页：工具版本、组件安装与训练预设
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs as NativeDialogs
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: page
    objectName: "settingsComponentsPage"
    signal closeRequested()

    // 3c：裁剪页「更换」把 section 切到 3 并发一次 focus 请求，这里接住并聚焦下拉。
    Connections {
        target: Shell.settings
        function onSeparationFocusTokenChanged() {
            page.openManagement("install")
            Qt.callLater(page.focusSeparationPicker)
        }
    }
    function focusSeparationPicker() {
        if (!separationPicker || page.managementSection !== 1) return
        const view = installScroll.contentItem
        view.contentY = Math.max(0, Math.min(view.contentHeight - view.height,
                                      separationCard.mapToItem(view.contentItem, 0, 0).y - 16))
        separationPicker.focusCombo()
    }

    // 0 工具管理 / 1 组件安装 / 2 组件调试 / 3 下载与修复 / 4 训练预设
    property int managementSection: 0
    // 页签内容装载标记。packagesLoaded 同时也是外部场景直接置位的装载开关
    property bool packagesLoaded: false
    property bool debugLoaded: false
    property bool presetsLoaded: false
    property bool installerLoaded: false
    property bool installerExpanded: false
    property bool closeWhenDone: false
    readonly property bool waitForInstall: Shell.installer.busy || Shell.installer.asrModelsBusy || deskTranslator.installing
    readonly property bool componentBusy: Shell.installer.busy || Shell.installer.localGsvBusy || deskTranslator.installing
    readonly property bool operationBusy: componentBusy || Shell.installer.asrModelsBusy
    // 工具包作业与安装器作业都会写 tool/ 树：页签切换与页签条一起冻结
    readonly property bool tabsBusy: operationBusy || Shell.packages.busy
    readonly property bool hasOpenSubdialog: localGsv.hasOpenDialog || speakerSimilarityZip.visible
                                             || asrModels.hasOpenDialog || deskTranslator.hasOpenDialog
                                             || (packagesLoader.item ? packagesLoader.item.hasOpenSubdialog : false)
    readonly property var tabKeys: ["packages", "install", "catalog", "installer", "presets"]
    readonly property var tabNames: ["settingsPackagesTab", "settingsInstallerTab", "settingsComponentsOverview",
                                     "settingsDownloadTab", "settingsPresetsTab"]
    readonly property var tabLabels: [
        page.text("tools.integrated.manage"),
        page.text("tools.integrated.install"),
        page.text("tools.integrated.catalog"),
        page.text("tools.integrated.download"),
        page.text("tools.integrated.presets")
    ]

    function text(key) { return I18n.language !== "" ? I18n.text(key) : "" }
    function importOptionalArchive(operation, path) {
        if (operation === "asr_runtime") Shell.installer.importAsrRuntime(path)
        else Shell.installer.importSpeakerSimilarity(path)
    }
    function openManagement(key) {
        // 作业进行中不允许换页签：页签条文案与禁用态同步冻结，避免半途改视图
        if (page.tabsBusy) return
        let target = 0
        if (key === "packages") target = 0
        else if (key === "install" || key === "manage" || key === "asr_models") target = 1
        else if (key === "catalog" || key === "overview") target = 2
        else if (key === "installer") target = 3
        else if (key === "presets") target = 4
        if (target === 0) page.packagesLoaded = true
        else if (target === 2) page.debugLoaded = true
        else if (target === 3) { page.installerLoaded = true; page.installerExpanded = true }
        else if (target === 4) page.presetsLoaded = true
        page.managementSection = target
    }
    function requestClose() {
        if (packagesLoader.item && packagesLoader.item.hasOpenSubdialog) { packagesLoader.item.closeDialogs(); return }
        if (speakerSimilarityZip.visible) { speakerSimilarityZip.close(); return }
        if (asrModels.hasOpenDialog) { asrModels.closeDialogs(); return }
        if (deskTranslator.hasOpenDialog) { deskTranslator.closeDialogs(); return }
        if (hasOpenSubdialog) { localGsv.closeDialogs(); return }
        if (Shell.installer.localGsvBusy) Shell.installer.cancelLocalGsv()
        if (waitForInstall) {
            if (!closeWhenDone) {
                closeWhenDone = true
                if (Shell.installer.busy) Shell.installer.cancel()
                if (Shell.installer.asrModelsBusy) Shell.installer.requestAsrModels("cancel", {})
                if (deskTranslator.installing) deskTranslator.cancelInstall()
            }
            return
        }
        closeWhenDone = false
        closeRequested()
    }
    onWaitForInstallChanged: if (closeWhenDone && !waitForInstall) requestClose()
    // 调试页/预设页常驻装载：内容来自已投影的控制器属性，不触发新的 IPC
    Component.onCompleted: {
        page.debugLoaded = true
        page.presetsLoaded = true
        if (page.managementSection === 0) page.packagesLoaded = true
        // B6：首开即拉取分离配置，不把已存路径谎报成未配置。
        Shell.clip.refreshSeparation()
    }
    Connections {
        target: Shell
        function onSettingsToolRequested(key) { page.openManagement(key) }
    }
    NativeDialogs.FileDialog {
        id: speakerSimilarityZip
        property string operation
        title: page.text("tools.speaker_similarity.import")
        nameFilters: [page.text("tools.packages.zip_filter")]
        onAccepted: page.importOptionalArchive(operation, Shell.localPath(selectedFile))
    }
    // 去背景音乐：环境 Python 与权重文件由用户自备，这里只登记路径（IN 偏好键）。
    NativeDialogs.FileDialog {
        id: separationPythonDialog
        title: page.text("settings.separation.python")
        nameFilters: [page.text("settings.separation.filter_python")]
        onAccepted: {
            separationPythonField.text = Shell.localPath(selectedFile)
            Shell.clip.setSeparationPaths(separationPythonField.text, separationModelField.text)
        }
    }
    NativeDialogs.FileDialog {
        id: separationModelDialog
        title: page.text("settings.separation.model")
        nameFilters: [Shell.clip.separationBackend === "mini_onnx"
                      ? page.text("settings.separation.filter_onnx")
                      : page.text("settings.separation.filter_model")]
        onAccepted: {
            separationModelField.text = Shell.localPath(selectedFile)
            Shell.clip.setSeparationPaths(separationPythonField.text, separationModelField.text)
        }
    }

    component ToolTab: AbstractButton {
        id: tabButton
        property int index: -1
        objectName: page.tabNames[tabButton.index]
        implicitHeight: 34
        implicitWidth: tabCaption.implicitWidth + 40
        enabled: !page.tabsBusy
        focusPolicy: Qt.StrongFocus
        Accessible.name: tabCaption.text
        onClicked: page.openManagement(page.tabKeys[tabButton.index])
        contentItem: Text {
            id: tabCaption
            text: page.tabLabels.length > tabButton.index ? page.tabLabels[tabButton.index] : ""
            textFormat: Text.PlainText
            color: page.managementSection === tabButton.index ? Shell.theme.text : Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontBody
            font.weight: page.managementSection === tabButton.index ? Font.DemiBold : Font.Normal
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle {
            radius: Shell.theme.radiusMd
            color: page.managementSection === tabButton.index ? Shell.theme.surface
                 : tabButton.hovered ? Shell.theme.hover : "transparent"
            border.width: tabButton.activeFocus ? 2 : (page.managementSection === tabButton.index ? 1 : 0)
            border.color: tabButton.activeFocus ? Shell.theme.focusRing : Shell.theme.borderStrong
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // 页头：工具管理 + 说明 + 刷新/关闭
        Rectangle {
            id: toolsHeader
            Layout.fillWidth: true
            implicitHeight: heading.implicitHeight + 30
            color: Shell.theme.surface
            RowLayout {
                id: heading
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: 20
                anchors.rightMargin: 20
                spacing: 12
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Text {
                        Layout.fillWidth: true
                        text: page.text("tools.integrated.manage")
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontTitle
                        font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: text !== ""
                        text: page.text("tools.integrated.subtitle")
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        wrapMode: Text.Wrap
                    }
                }
                FxButton {
                    objectName: "packagesReload"
                    label: page.text("tools.reload")
                    enabled: !page.tabsBusy
                    onActivated: Shell.packages.reload()
                }
                FxButton {
                    objectName: "settingsComponentsClose"
                    label: page.text("settings.close")
                    onActivated: page.requestClose()
                }
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Shell.theme.border
            }
        }

        // 页签条
        Rectangle {
            id: tabBar
            Layout.fillWidth: true
            implicitHeight: 46
            color: Shell.theme.surface
            Row {
                anchors.left: parent.left
                anchors.leftMargin: 12
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 6
                spacing: 4
                ToolTab { index: 0 }
                ToolTab { index: 1 }
                ToolTab { index: 2 }
                ToolTab { index: 3 }
                ToolTab { index: 4 }
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Shell.theme.border
            }
        }

        // 页签内容
        StackLayout {
            id: sections
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: Math.max(0, Math.min(4, page.managementSection))

            // 0. 工具管理（两栏：已登记工具 + 详情/版本/安装记录）
            Item {
                Loader {
                    id: packagesLoader
                    objectName: "settingsPackagesLoader"
                    anchors.fill: parent
                    anchors.margins: 14
                    active: page.packagesLoaded || page.managementSection === 0
                    sourceComponent: ToolPackagesPanel {
                        onInstallRequested: if (packagesLoader.item) packagesLoader.item.showInspection()
                    }
                }
            }

            // 1. 组件安装（本地 GSV 来源 + 其他组件 + ASR 模型）
            Item {
                ScrollView {
                    id: installScroll
                    anchors.fill: parent
                    anchors.margins: 14
                    clip: true
                    contentWidth: availableWidth
                    ScrollBar.vertical: VScrollBar { }
                    ColumnLayout {
                        width: Math.max(0, Math.min(1120, installScroll.availableWidth - 16))
                        x: (installScroll.availableWidth - width) / 2
                        spacing: 18
                        Item { implicitHeight: 4 }
                        LocalGsvSettings {
                            id: localGsv
                            Layout.fillWidth: true
                            otherJobBusy: page.waitForInstall
                        }
                        DeskTranslatorSettings {
                            id: deskTranslator
                            Layout.fillWidth: true
                            otherJobBusy: Shell.installer.busy || Shell.installer.localGsvBusy || Shell.installer.asrModelsBusy
                        }
                        Repeater {
                            model: ["speaker_similarity", "asr_runtime"]
                            delegate: Rectangle {
                                id: optionalCard
                                required property string modelData
                                readonly property bool recognition: modelData === "asr_runtime"
                                objectName: recognition ? "settingsAsrRuntime" : "settingsSpeakerSimilarity"
                                Layout.fillWidth: true
                                implicitHeight: speakerSimilarityContent.implicitHeight + 28
                                color: speakerSimilarityDrop.containsDrag ? Shell.theme.tint : Shell.theme.surface
                                border.color: speakerSimilarityDrop.containsDrag ? Shell.theme.accent : Shell.theme.border
                                radius: 10
                                onVisibleChanged: if (visible) {
                                    if (recognition) Shell.installer.refreshAsrRuntime()
                                    else Shell.installer.refreshSpeakerSimilarity()
                                }
                                DropArea {
                                    id: speakerSimilarityDrop
                                    objectName: optionalCard.recognition ? "asrRuntimeDropArea" : "speakerSimilarityDropArea"
                                    anchors.fill: parent
                                    keys: ["text/uri-list"]
                                    enabled: page.managementSection === 1 && !page.operationBusy
                                    onDropped: function(drop) {
                                        if (!drop.hasUrls) return
                                        const archive = drop.urls.length === 1 ? Shell.localPath(drop.urls[0]) : ""
                                        page.importOptionalArchive(optionalCard.modelData, archive)
                                        if (archive.toLowerCase().endsWith(".zip"))
                                            drop.accept(Qt.CopyAction)
                                    }
                                }
                                ColumnLayout {
                                    id: speakerSimilarityContent
                                    anchors.fill: parent
                                    anchors.margins: 14
                                    spacing: 6
                                    readonly property var status: optionalCard.recognition ? Shell.installer.asrRuntime : Shell.installer.speakerSimilarity
                                    readonly property var cpuInstall: Shell.installer.asrInstalls.runtime || ({})
                                    readonly property string phase: optionalCard.recognition ? (cpuInstall.phase || "")
                                        : Shell.installer.operation === optionalCard.modelData ? Shell.installer.phase : ""
                                    readonly property bool installing: phase === "starting" || phase === "running"
                                    readonly property string stage: optionalCard.recognition ? (cpuInstall.installer_phase || "") : Shell.installer.speakerSimilarityStage
                                    readonly property string progressKey: optionalCard.recognition ? ({extract_archive: "asr.runtime.reading_archive",
                                        verify_payload: "asr.runtime.verifying", install_runtime: "asr.runtime.preparing"})[stage] || "tools.installer.running"
                                        : ({download: "tools.speaker_similarity.downloading",
                                        extract_archive: "tools.speaker_similarity.reading_archive", verify_payload: "tools.speaker_similarity.verifying",
                                        install_runtime: "tools.speaker_similarity.preparing"})[stage] || "tools.installer.running"
                                    RowLayout {
                                        Layout.fillWidth: true
                                        Text {
                                            Layout.fillWidth: true
                                            text: page.text(optionalCard.recognition ? "asr.runtime.title" : "tools.speaker_similarity.title")
                                            color: Shell.theme.text
                                            font.pixelSize: 15
                                            font.weight: Font.DemiBold
                                            wrapMode: Text.Wrap
                                        }
                                        FxButton {
                                            objectName: optionalCard.recognition ? "cancelAsrRuntime" : "installSpeakerSimilarity"
                                            visible: speakerSimilarityContent.installing || (!optionalCard.recognition && !speakerSimilarityContent.status.installed)
                                            enabled: speakerSimilarityContent.installing || (!page.operationBusy && !!speakerSimilarityContent.status.download_size)
                                            label: page.text(speakerSimilarityContent.installing ? "tools.speaker_similarity.cancel" : "tools.speaker_similarity.install")
                                            onActivated: {
                                                if (speakerSimilarityContent.installing) Shell.installer.cancel()
                                                else Shell.installer.installSpeakerSimilarity()
                                            }
                                        }
                                        FxButton {
                                            objectName: optionalCard.recognition ? "importAsrRuntime" : "importSpeakerSimilarity"
                                            visible: page.managementSection === 1 && !speakerSimilarityContent.installing
                                            enabled: !page.operationBusy
                                            label: page.text("tools.speaker_similarity.import")
                                            onActivated: { speakerSimilarityZip.operation = optionalCard.modelData; speakerSimilarityZip.open() }
                                        }
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: page.text(optionalCard.recognition ? "asr.runtime.note" : "tools.speaker_similarity.note")
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: 12
                                        wrapMode: Text.Wrap
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        readonly property var status: speakerSimilarityContent.status
                                        readonly property bool sameVersion: speakerSimilarityContent.phase === "done"
                                                                            && speakerSimilarityContent.stage === "already_installed"
                                        text: speakerSimilarityContent.installing ? page.text(speakerSimilarityContent.progressKey)
                                              : optionalCard.recognition ? (typeof status.installed === "boolean"
                                                  ? page.text(status.installed ? "asr.runtime.installed" : "asr.runtime.not_installed")
                                                      + (status.installed && status.version ? " · " + status.version : "") : "")
                                              : status.installed ? page.text(sameVersion ? "tools.speaker_similarity.already_installed" : "tools.speaker_similarity.installed")
                                                                   + (status.installed_size ? " · " + status.installed_size : "")
                                              : status.download_size ? page.text("tools.speaker_similarity.download") + " " + status.download_size : ""
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: 12
                                        wrapMode: Text.Wrap
                                    }
                                    FxProgressBar {
                                        objectName: optionalCard.recognition ? "asrRuntimeInstallProgress" : "speakerSimilarityInstallProgress"
                                        Layout.fillWidth: true
                                        visible: speakerSimilarityContent.installing
                                        indeterminate: true
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        visible: page.managementSection === 1 && !speakerSimilarityContent.installing
                                        text: speakerSimilarityContent.phase === "cancelled"
                                              ? page.text("tools.speaker_similarity.cancelled")
                                              : page.text(optionalCard.recognition ? "asr.runtime.drop" : "tools.speaker_similarity.drop")
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: 12
                                        wrapMode: Text.Wrap
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        objectName: optionalCard.recognition ? "asrRuntimeInstallError" : "similarityInstallError"
                                        visible: text !== ""
                                        text: optionalCard.recognition ? (speakerSimilarityContent.cpuInstall.error || "")
                                            : Shell.installer.operation === optionalCard.modelData ? Shell.installer.errorLabel : ""
                                        color: Shell.theme.failure
                                        font.pixelSize: 12
                                        wrapMode: Text.Wrap
                                    }
                                }
                            }
                        }
                        AsrModelsSettings {
                            id: asrModels
                            Layout.fillWidth: true
                            componentBusy: page.componentBusy
                        }
                        // ---- 素材处理：去背景音乐（用户自备 Python 环境与权重）----
                        Rectangle {
                            Layout.fillWidth: true
                            radius: 10
                            color: Shell.theme.surface
                            border.width: 1; border.color: Shell.theme.border
                            implicitHeight: separationCard.implicitHeight + 28
                            ColumnLayout {
                                id: separationCard
                                x: 14; y: 14
                                width: parent.width - 28
                                spacing: 6
                                Text {
                                    Layout.fillWidth: true
                                    text: page.text("settings.separation.title")
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontSubtitle
                                    font.weight: Font.DemiBold
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: page.text("settings.separation.subtitle")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    wrapMode: Text.Wrap
                                }
                                SeparationModelPicker {
                                    id: separationPicker
                                    Layout.fillWidth: true
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: Shell.theme.spaceSm
                                    Text {
                                        // 264：ja「モデルファイル（同じフォルダーに
                                        // config.yaml が必要）」自然宽 260.9px。
                                        Layout.preferredWidth: 264
                                        text: page.text("settings.separation.python")
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: Shell.theme.fontCaption
                                    }
                                    FxTextField {
                                        id: separationPythonField
                                        objectName: "settingsSeparationPython"
                                        Layout.fillWidth: true
                                        text: Shell.clip.separationPython
                                        onEditingFinished: Shell.clip.setSeparationPaths(
                                                              text, separationModelField.text)
                                    }
                                    FxButton {
                                        label: page.text("settings.separation.browse")
                                        onActivated: separationPythonDialog.open()
                                    }
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: Shell.theme.spaceSm
                                    Text {
                                        Layout.preferredWidth: 264
                                        text: Shell.clip.separationBackend === "mini_onnx"
                                              ? page.text("settings.separation.model_onnx")
                                              : page.text("settings.separation.model")
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: Shell.theme.fontCaption
                                    }
                                    FxTextField {
                                        id: separationModelField
                                        objectName: "settingsSeparationModel"
                                        Layout.fillWidth: true
                                        text: Shell.clip.separationModel
                                        onEditingFinished: Shell.clip.setSeparationPaths(
                                                              separationPythonField.text, text)
                                    }
                                    FxButton {
                                        label: page.text("settings.separation.browse")
                                        onActivated: separationModelDialog.open()
                                    }
                                }
                                Text {
                                    Layout.fillWidth: true
                                    visible: Shell.clip.separationConfigured
                                    text: page.text("settings.separation.saved")
                                    color: Shell.theme.success
                                    font.pixelSize: Shell.theme.fontMicro
                                }
                                Text {
                                    Layout.fillWidth: true
                                    visible: !Shell.clip.separationConfigured
                                    text: Shell.clip.separationReasonLabel !== ""
                                          ? Shell.clip.separationReasonLabel
                                          : page.text("settings.separation.not_configured")
                                    // B7：检测中用中性色，未配置才是失败色。
                                    color: Shell.clip.separationChecking
                                           ? Shell.theme.textSecondary : Shell.theme.failure
                                    font.pixelSize: Shell.theme.fontMicro
                                    wrapMode: Text.Wrap
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: page.text("settings.separation.boundary")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    wrapMode: Text.Wrap
                                }
                            }
                        }
                        // ---- 默认说话人（.list 说话人字段缺省；留空回落素材库目录名）----
                        Rectangle {
                            Layout.fillWidth: true
                            radius: 10
                            color: Shell.theme.surface
                            border.width: 1; border.color: Shell.theme.border
                            implicitHeight: defaultSpeakerCard.implicitHeight + 28
                            ColumnLayout {
                                id: defaultSpeakerCard
                                x: 14; y: 14
                                width: parent.width - 28
                                spacing: 6
                                Text {
                                    Layout.fillWidth: true
                                    text: page.text("settings.default_speaker")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontCaption
                                    wrapMode: Text.Wrap
                                }
                                FxTextField {
                                    objectName: "settingsDefaultSpeaker"
                                    Layout.fillWidth: true
                                    text: Shell.clip.defaultSpeaker
                                    onEditingFinished: Shell.clip.setDefaultSpeaker(text)
                                }
                            }
                        }
                        Item { implicitHeight: 12 }
                    }
                }
            }

            // 2. 组件调试（现有 ComponentDebugPage 的调试部分）
            Item {
                ScrollView {
                    id: debugScroll
                    anchors.fill: parent
                    anchors.margins: 14
                    clip: true
                    contentWidth: availableWidth
                    ScrollBar.vertical: VScrollBar { }
                    ColumnLayout {
                        width: Math.max(0, Math.min(1120, debugScroll.availableWidth - 16))
                        x: (debugScroll.availableWidth - width) / 2
                        spacing: 0
                        Item { implicitHeight: 4 }
                        Loader {
                            id: debugLoader
                            objectName: "settingsComponentDebugLoader"
                            Layout.fillWidth: true
                            active: page.debugLoaded
                            Layout.preferredHeight: item ? item.implicitHeight : 0
                            sourceComponent: ComponentDebugPage { mode: "debug" }
                        }
                        Item { implicitHeight: 12 }
                    }
                }
            }

            // 3. 下载与修复（现有 FFmpeg 下载/修复安装器区块）
            Item {
                ScrollView {
                    id: downloadScroll
                    anchors.fill: parent
                    anchors.margins: 14
                    clip: true
                    contentWidth: availableWidth
                    ScrollBar.vertical: VScrollBar { }
                    ColumnLayout {
                        width: Math.max(0, Math.min(1120, downloadScroll.availableWidth - 16))
                        x: (downloadScroll.availableWidth - width) / 2
                        spacing: 14
                        Item { implicitHeight: 4 }
                        FxButton {
                            objectName: "settingsInstallerAdvanced"
                            label: page.text("tools.local_gsv.ffmpeg")
                            mode: page.installerExpanded ? 3 : Shell.appearance.buttonFx
                            enabled: !page.operationBusy
                            onActivated: { page.installerLoaded = true; page.installerExpanded = !page.installerExpanded }
                        }
                        Text {
                            Layout.fillWidth: true
                            visible: page.installerExpanded
                            text: page.text("tools.integrated.download_note")
                            color: Shell.theme.textSecondary
                            font.pixelSize: 12
                            wrapMode: Text.Wrap
                        }
                        Loader {
                            id: installerLoader
                            objectName: "settingsInstallerLoader"
                            Layout.fillWidth: true
                            Layout.preferredHeight: width < 940 ? 1400 : 820
                            active: page.installerLoaded
                            visible: page.installerExpanded
                            sourceComponent: InstallerPanel { enabled: !Shell.installer.localGsvBusy }
                        }
                        Item { implicitHeight: 12 }
                    }
                }
            }

            // 4. 训练预设（现有 ComponentDebugPage 的预设部分）
            Item {
                ScrollView {
                    id: presetsScroll
                    anchors.fill: parent
                    anchors.margins: 14
                    clip: true
                    contentWidth: availableWidth
                    ScrollBar.vertical: VScrollBar { }
                    ColumnLayout {
                        width: Math.max(0, Math.min(1120, presetsScroll.availableWidth - 16))
                        x: (presetsScroll.availableWidth - width) / 2
                        spacing: 0
                        Item { implicitHeight: 4 }
                        Loader {
                            id: presetsLoader
                            objectName: "settingsPresetsLoader"
                            Layout.fillWidth: true
                            active: page.presetsLoaded
                            Layout.preferredHeight: item ? item.implicitHeight : 0
                            sourceComponent: ComponentDebugPage { mode: "presets" }
                        }
                        Item { implicitHeight: 12 }
                    }
                }
            }
        }

        // 底部动作条（工具管理页）
        Rectangle {
            id: actionBar
            Layout.fillWidth: true
            Layout.preferredHeight: visible ? 62 : 0
            visible: page.managementSection === 0
            color: Shell.theme.surface
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                height: 1
                color: Shell.theme.border
            }
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 20
                anchors.rightMargin: 20
                spacing: 10
                Text {
                    Layout.fillWidth: true
                    text: page.text("tools.integrated.registry_note")
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    elide: Text.ElideRight
                }
                FxButton {
                    label: page.text("tools.packages.inspect")
                    enabled: !page.tabsBusy
                    onActivated: if (packagesLoader.item) packagesLoader.item.showInspection()
                }
                PrimaryButton {
                    objectName: "packagesInspect"
                    label: page.text("tools.packages.pick_zip")
                    enabled: !page.tabsBusy
                    onActivated: if (packagesLoader.item) packagesLoader.item.openArchivePicker()
                }
            }
        }
    }
}
