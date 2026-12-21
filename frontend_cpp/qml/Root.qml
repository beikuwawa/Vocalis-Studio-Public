// 壳：标题栏 + 页面栈 + 状态条三层。
//
// 页面栈之外不再放任何项目级页头/页签：业务页（1/2/3 训练、4 组合试听、5 工具
// 工作台、6 陆战、8 空战、9 校对打包）在页面内自带设计稿的 `.pghead`（← 工作流 ·
// 标题 · 状态 pill · 右侧动作），项目工作区（7）自带 29/30 稿页内页头。旧全局
// `ProjectHeader` / `ToolsWorkspaceHeader` / `WorkspaceTabs` / `FailureBar` 已移除；
// 失败信息不再占一整条壳横幅，落到状态条左侧（`workspaceErrorHint`）与页面自身提示。
//
// 导航闭环：业务页页内「← 工作流」→ `Shell.showProjectOverview()`（概览/画布）；
// 标题栏返回按钮 → `Shell.returnFromBusinessPage()`（业务页回项目列表，列表回首页）；
// 状态条「返回首页」始终可用。入口迁移表见 docs / 交付说明。
//
// 纪律：QML 零 JS（无函数、无循环、无字符串拼接）；数据派生全部由 C++ 出，
// 页面控制器由 `Shell` 单例暴露（精确类型单例，不用上下文属性 / required 传参）。
// 惰性：`Shell.*Loaded` 一旦为真就不再回退 → Loader 首次切到该页才实例化，
// 之后保活（切页不丢滚动、选中与播放位置）。
import QtQuick
import QtQuick.Window
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

ApplicationWindow {
    id: root
    flags: Qt.Window | Qt.FramelessWindowHint
    // Logical-pixel dimensions: stay within the available screen at any DPI.
    width: Math.min(1440, Screen.desktopAvailableWidth - 48)
    height: Math.min(1000, Screen.desktopAvailableHeight - 48)
    minimumWidth: Math.min(960, Screen.desktopAvailableWidth - 48)
    minimumHeight: Math.min(600, Screen.desktopAvailableHeight - 48)
    visible: true
    color: Shell.theme.bg
    title: Shell.windowTitle
    // Diagnostic instances explicitly disable native activation before opening
    // auxiliary windows. Real user navigation keeps normal window activation.
    property bool allowWindowActivation: true

    Popup {
        id: previewNotice
        objectName: "previewNotice"
        parent: Overlay.overlay
        anchors.centerIn: parent
        padding: 20
        background: Rectangle { radius: 14; color: Shell.theme.surface; border.color: Shell.theme.border }
        contentItem: Label {
            text: I18n.text("release.coming_soon")
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontBody
            font.weight: Font.DemiBold
        }
        Timer { id: previewTimeout; interval: 1800; onTriggered: previewNotice.close() }
        Connections {
            target: Shell
            function onPreviewNoticeRequested() {
                previewNotice.open()
                previewTimeout.restart()
            }
        }
    }
    property bool startupReady: false
    property real startupProgress: 0
    property bool startupMinimumElapsed: false
    property bool startupPresentationStarted: false
    // 硬收尾标记：离屏/无动画帧时遮罩可能停在淡出中途（启动动画残留的 V 标）
    property bool startupFinishHard: false
    readonly property bool startupCanReveal: startupReady
        && (startupMinimumElapsed || !Shell.theme.animationsEnabled)
    // 启动遮罩兜底：正常路径靠 frameSwapped →
    Timer {
        id: startupRevealFallback
        interval: 1200
        repeat: false
        running: root.startupReady && !root.startupPresentationStarted
                 && !root.startupMinimumElapsed
        onTriggered: root.startupMinimumElapsed = true
    }
    Timer {
        id: startupRevealGuard
        interval: 2800
        repeat: false
        running: root.startupReady && !root.startupFinishHard
        onTriggered: {
            root.startupFinishHard = true
            if (root.startupProgress < 1) {
                root.startupMinimumElapsed = true
                // Behavior 关闭后再赋值，避免补满进度又被动画拖住
                Qt.callLater(function() { root.startupProgress = 1 })
            }
        }
    }
    property real pageArrival: 1
    property real landingArrival: 1
    property int arrivalDirection: 1
    property int lastVisualPage: 0
    property rect projectPortalBounds: Qt.rect(0, 0, 0, 0)
    property bool portalReturning: false
    property real portalProgress: 1
    // 业务页 = 页面内自带的工程页。它们不再套旧项目壳
    readonly property bool businessPage: (Shell.page >= 1 && Shell.page <= 6)
                                         || Shell.page === 8 || Shell.page === 9
                                         || Shell.page === 11

    onStartupCanRevealChanged: if (startupCanReveal) startupProgress = 1
    Connections {
        target: root.startupPresentationStarted ? null : root
        function onFrameSwapped() {
            root.startupPresentationStarted = true
            if (Shell.theme.animationsEnabled) startupMark.play()
            else startupMark.showComplete()
        }
    }
    Behavior on startupProgress {
        // 硬收尾时直接落值，不再走动画（正常路径在 2800ms 前已是 1，不会触发）
        enabled: !root.startupFinishHard
        NumberAnimation {
            duration: Shell.theme.animationsEnabled ? 540 : 0
            easing.type: Easing.Linear
        }
    }
    NumberAnimation {
        id: pageArrivalAnimation
        target: root; property: "pageArrival"; from: 0; to: 1
        duration: 190; easing.type: Easing.OutCubic
    }
    NumberAnimation {
        id: landingArrivalAnimation
        target: root; property: "landingArrival"; from: 0; to: 1
        duration: 510
        easing.type: Easing.Linear
    }
    NumberAnimation {
        id: portalAnimation
        target: root; property: "portalProgress"; from: 0; to: 1
        duration: root.portalReturning ? 500 : 310
        easing.type: Easing.BezierSpline
        easing.bezierCurve: root.portalReturning ? [0.35, 0, 0.25, 1, 1, 1] : [0.22, 0.78, 0.2, 1, 1, 1]
    }
    function projectPage(page) { return page >= 1 && page <= 3 || page === 6 || page === 7 || page === 8 || page === 9 }
    function arrivePage(previous, next) {
        pageArrivalAnimation.stop()
        portalAnimation.stop()
        landingArrivalAnimation.stop()
        landingArrival = 1
        pageArrival = 1
        if (!startupReady || !Shell.theme.animationsEnabled) return
        const crossingWorkspace = (previous === 0 && next === 7) || (previous === 7 && next === 0)
        if (Shell.workspaceWorkflow === "tools" && !crossingWorkspace) return
        if ((previous === 0 && next === 7) || (next === 0 && projectPage(previous))) {
            if (next === 0 && homeLoader.item) {
                const bounds = Shell.workspaceWorkflow === "tools" ? homeLoader.item.toolsEntryBounds()
                                                                   : homeLoader.item.projectEntryBounds
                const origin = homeLoader.item.mapToItem(workspaceBody, bounds.x, bounds.y)
                projectPortalBounds = Qt.rect(origin.x, origin.y, bounds.width, bounds.height)
            }
            if (projectPortalBounds.width > 0) {
                portalReturning = next === 0
                portalProgress = 0
                portalAnimation.restart()
            }
            if (next === 7) {
                landingArrival = 0
                landingArrivalAnimation.restart()
            }
        } else if (projectPage(next) && !(previous >= 1 && previous <= 3 && next >= 1 && next <= 3)
                   && Shell.fx.phase === 0) {
            arrivalDirection = next >= previous ? 1 : -1
            pageArrival = 0
            pageArrivalAnimation.restart()
        }
    }
    Connections {
        target: Shell
        function onPageChanged() {
            const previous = root.lastVisualPage
            root.lastVisualPage = Shell.page
            root.arrivePage(previous, Shell.page)
        }
    }
    // 有活动任务时关窗需显式确认（ASR/训练/打包/作者/推理/导出）。
    Popup {
        id: datasetChoice
        objectName: "verifiedDatasetChoice"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(536, parent.width - 44)
        padding: 22
        modal: true
        focus: true
        property string taskKind
        property var matches: []
        readonly property string owner: Shell.client.openedPath + "/" + Shell.training.currentSpeakerId
                                        + "/" + Shell.training.profileVersion
        onOwnerChanged: if (opened) close()
        background: Rectangle { radius: 16; color: Shell.theme.surface; border.color: Shell.theme.border }
        Connections {
            target: Shell.training
            function onDatasetSelectionRequired(kind, ids) {
                datasetChoice.taskKind = kind
                datasetChoice.matches = ids
                chosenDataset.currentIndex = -1
                datasetChoice.open()
            }
        }
        contentItem: ColumnLayout {
            spacing: 14
            Label { text: qsTr("选择已验证的数据集"); font.pixelSize: 20; font.bold: true }
            Label { text: qsTr("多份数据集与当前说话人、版本和标注相符，请指定本次使用的一份。") }
            FxComboBox {
                id: chosenDataset
                objectName: "verifiedDatasetId"
                Layout.fillWidth: true
                model: datasetChoice.matches
                label: currentIndex < 0 ? qsTr("请选择数据集") : datasetChoice.matches[currentIndex] || ""
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                FxButton { label: qsTr("取消"); onActivated: datasetChoice.close() }
                PrimaryButton {
                    objectName: "submitVerifiedDataset"
                    label: qsTr("确认并继续")
                    enabled: chosenDataset.currentIndex >= 0 && Shell.training.canSubmitTraining
                    onActivated: {
                        const id = datasetChoice.matches[chosenDataset.currentIndex]
                        datasetChoice.close()
                        Shell.training.submitWithDataset(datasetChoice.taskKind, id)
                    }
                }
            }
        }
    }

    property bool quitConfirmed: false

    // The opaque window background stays visible throughout page fades.
    // Do not instantiate the retired decorative grid or use it as glass input.
    Component.onCompleted: {
        GlassBackdrop.layer = null
    }

    ReferenceManager { id: referenceWindow; controller: Shell.infer.referenceManager; transientParent: root }

    function finishApplicationExit() {
        if (quitConfirmed) return
        quitConfirmed = true
        // A hidden tool window can veto Qt's implicit last-window quit. Once
        // approved, end the event loop without another round of close requests.
        if (audioDeskWindow) audioDeskWindow.hide()
        referenceWindow.hide()
        root.hide()
        Qt.exit(0)
    }

    function confirmCurrentWorkspaceLeave() {
        return !projectWorkspaceLoader.visible || !projectWorkspaceLoader.item
                || projectWorkspaceLoader.item.confirmWorkspaceLeave()
    }
    onClosing: function(close) {
        // Before the handshake there is no service request to await; reuse aboutToQuit cleanup.
        if (!root.startupReady && Shell.client.state !== "ready" && !Shell.hasActiveWork) {
            close.accepted = false
            finishApplicationExit()
            return
        }
        if (quitConfirmed) return
        // Close the active editor through its existing Save/Discard/Cancel path
        // before a second request can close the workspace underneath it.
        if (settingsWindow.visible) {
            close.accepted = false
            settingsWindow.requestClose()
            return
        }
        if (projectMigrationHost.opened) {
            close.accepted = false
            projectMigrationHost.requestClose()
            return
        }
        if (Shell.author.windowHost.active) {
            close.accepted = false
            Shell.author.requestClose()
            return
        }
        if (Shell.annotate.editor.active) {
            close.accepted = false
            Shell.annotate.editor.requestClose()
            return
        }
        if (Shell.infer.referenceManager.active) {
            close.accepted = false
            Shell.infer.referenceManager.requestClose()
            return
        }
        if (Shell.deferCloseForProductionText()) {
            close.accepted = false
            return
        }
        if (!confirmCurrentWorkspaceLeave()) {
            close.accepted = false
            return
        }
        close.accepted = false
        Shell.requestApplicationExit()
    }

    Connections {
        target: Shell
        function onProductionTextReadyToClose() { root.close() }
        function onExitDialogRequested() { quitDialog.open() }
        function onApplicationReadyToQuit() { root.finishApplicationExit() }
    }

    Popup {
        id: quitDialog
        objectName: "quitConfirmDialog"
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: 440
        closePolicy: Shell.exitCommitted ? Popup.NoAutoClose : Popup.CloseOnEscape
        onAboutToHide: if (!root.quitConfirmed && !Shell.exitCommitted) Shell.cancelApplicationExit()
        background: Rectangle {
            color: Qt.rgba(Shell.theme.surface.r, Shell.theme.surface.g,
                           Shell.theme.surface.b, 0.95)
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            I18nText {
                catalogKey: "shell.exit.title"
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                Layout.fillWidth: true
            }
            Text {
                text: Shell.exitStatus
                textFormat: Text.PlainText
                visible: text.length > 0
                font.pixelSize: Shell.theme.fontCaption
                color: Shell.theme.textSecondary
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
            Text {
                text: Shell.lifecycleError
                textFormat: Text.PlainText
                visible: text.length > 0
                wrapMode: Text.Wrap
                color: Shell.theme.textSecondary
                Layout.fillWidth: true
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Item { Layout.fillWidth: true }
                FxButton {
                    objectName: "quitCancelButton"
                    label: I18n.language !== "" ? I18n.text("production.exit.cancel") : ""
                    visible: !Shell.exitCommitted
                    enabled: !Shell.exitCommitted
                    onActivated: quitDialog.close()
                }
                PrimaryButton {
                    objectName: "quitConfirmButton"
                    label: I18n.language !== "" ? I18n.text(Shell.exitCommitted
                        ? "shell.exit.recheck" : Shell.exitRetryable ? "shell.exit.retry" : "production.exit.finish") : ""
                    enabled: Shell.exitConfirmable || Shell.exitCommitted || Shell.exitRetryable
                    onActivated: Shell.exitCommitted ? Shell.checkExitStatus()
                        : Shell.exitRetryable ? Shell.requestApplicationExit() : Shell.confirmApplicationExit()
                }
            }
        }
    }

    Connections {
        target: Shell
        function onResidentHomeConfirmChanged() {
            if (Shell.residentHomeConfirmOpen) residentHomeDialog.open()
            else residentHomeDialog.close()
        }
    }

    Popup {
        id: residentHomeDialog
        objectName: "residentHomeDialog"
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(640, root.width - 48)
        closePolicy: Shell.residentHomeReleasing ? Popup.NoAutoClose : Popup.CloseOnEscape
        onClosed: Shell.cancelResidentHome()
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            I18nText {
                catalogKey: "production.home.title"
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                Layout.fillWidth: true
            }
            I18nText {
                catalogKey: Shell.residentHomeReleasing ? "production.home.releasing" : "production.home.body"
                wrapMode: Text.WordWrap
                color: Shell.theme.textSecondary
                Layout.fillWidth: true
            }
            Text {
                text: Shell.lifecycleError
                textFormat: Text.PlainText
                visible: text.length > 0
                wrapMode: Text.Wrap
                color: Shell.theme.textSecondary
                Layout.fillWidth: true
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Item { Layout.fillWidth: true }
                FxButton {
                    label: I18n.language !== "" ? I18n.text("production.home.cancel") : ""
                    enabled: !Shell.residentHomeReleasing
                    onActivated: Shell.cancelResidentHome()
                }
                FxButton {
                    label: I18n.language !== "" ? I18n.text("production.home.release") : ""
                    enabled: !Shell.residentHomeReleasing
                    onActivated: Shell.releaseResidentAndReturnHome()
                }
                PrimaryButton {
                    label: I18n.language !== "" ? I18n.text("production.home.keep") : ""
                    enabled: !Shell.residentHomeReleasing
                    onActivated: Shell.keepResidentAndReturnHome()
                }
            }
        }
    }

    Connections {
        target: Shell
        function onOpenConfirmChanged() {
            if (Shell.openConfirmOpen) openProjectDialog.open()
            else openProjectDialog.close()
        }
    }

    Popup {
        id: openProjectDialog
        objectName: "projectSwitchConfirmDialog"
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: 440
        closePolicy: Popup.CloseOnEscape
        onAboutToHide: Shell.cancelOpen()
        background: Rectangle {
            color: Qt.rgba(Shell.theme.surface.r, Shell.theme.surface.g,
                           Shell.theme.surface.b, 0.95)
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            I18nText {
                catalogKey: "shell.switch_project_title"
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                Layout.fillWidth: true
            }
            I18nText {
                catalogKey: "shell.switch_project_body"
                font.pixelSize: Shell.theme.fontCaption
                color: Shell.theme.textSecondary
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Item { Layout.fillWidth: true }
                FxButton {
                    objectName: "switchProjectStay"
                    label: I18n.language !== "" ? I18n.text("shell.switch_project_stay") : ""
                    onActivated: Shell.cancelOpen()
                }
                PrimaryButton {
                    objectName: "switchProjectAnyway"
                    label: I18n.language !== "" ? I18n.text("shell.switch_project_leave") : ""
                    onActivated: Shell.confirmOpen()
                }
            }
        }
    }

    // 离开工具台时的未导出剪辑确认（与关窗确认同一个壳、同一套按钮位置）。
    Connections {
        target: Shell
        function onLeaveConfirmChanged() {
            if (Shell.leaveConfirmOpen) leaveClipDialog.open()
            else leaveClipDialog.close()
        }
    }

    Popup {
        id: leaveClipDialog
        objectName: "clipLeaveConfirmDialog"
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: 440
        closePolicy: Popup.CloseOnEscape
        background: Rectangle {
            color: Qt.rgba(Shell.theme.surface.r, Shell.theme.surface.g,
                           Shell.theme.surface.b, 0.95)
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            I18nText {
                catalogKey: "shell.leave_clip_title"
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                Layout.fillWidth: true
            }
            I18nText {
                catalogKey: "shell.leave_clip_body"
                font.pixelSize: Shell.theme.fontCaption
                color: Shell.theme.textSecondary
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Item { Layout.fillWidth: true }
                FxButton {
                    objectName: "clipLeaveStay"
                    label: I18n.language !== "" ? I18n.text("shell.leave_clip_stay") : ""
                    onActivated: Shell.cancelLeave()
                }
                PrimaryButton {
                    objectName: "clipLeaveAnyway"
                    label: I18n.language !== "" ? I18n.text("shell.leave_clip_leave") : ""
                    onActivated: Shell.confirmLeave()
                }
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // ---- 标题栏（M5-shell，40px）：拖拽 + min/max/close，规格 GUIDE §3.1 ----
        // 窗口控制区固定「最小化 / 最大化·还原 / 关闭窗口」；返回语义由各业务页
        // 页头「← 工作流」、状态条「返回首页」与 Shell 导航逻辑承担，标题栏不再区分
        // 返回/关闭（backMode/showApplicationClose/backRequested 已移除）。
        TitleBar {
            Layout.fillWidth: true
            window: root
        }

        // Settings occupy the same content area; hiding does not unload project pages.
        Item {
            id: workspaceBody
            objectName: "workspaceBody"
            Layout.fillWidth: true
            Layout.fillHeight: true
            ColumnLayout {
                anchors.fill: parent
                spacing: 0
                visible: root.startupReady && (!settingsWindow.visible || settingsWindow.transitioning)
                enabled: visible && !settingsWindow.visible
                // 页头与状态条（返回首页）上，不再套壳

                // ---- 页面栈：落地页 / 01 / 02 / 03 / 04 / 工具台 ----
                Item {
                    id: pageStack
                    objectName: "workspacePageStack"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    // fade 过场（kind 0）：当前页淡出→切页→新页淡入（出+入各 150ms，
                    // 总时长 = 规格 300ms；保活 Loader 无法同屏交叉，差异登记对照表）。
                    property real legacyPageOpacity: Shell.fx.fadeMode && Shell.fx.phase !== 0 ? 0 : 1
                    opacity: legacyPageOpacity * (0.88 + 0.12 * root.pageArrival)
                    transform: Translate { x: root.arrivalDirection * 10 * (1 - root.pageArrival) }
                    Behavior on legacyPageOpacity {
                        NumberAnimation {
                            duration: Shell.theme.animationsEnabled ? Shell.fx.baseMs : 0
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }

                    Loader {
                        id: homeLoader
                        anchors.fill: parent
                        visible: Shell.page === 0
                        opacity: root.portalReturning && portalAnimation.running
                                 ? 0.40 + 0.60 * root.portalProgress : 1
                        active: root.startupReady
                        source: "PageHome.qml"
                    }
                    Binding {
                        target: homeLoader.item
                        property: "entranceProgress"
                        value: root.startupProgress
                        when: homeLoader.item !== null
                    }
                    Connections {
                        target: homeLoader.item
                        function onWorkspaceEntryActivated(bounds) {
                            const origin = homeLoader.item.mapToItem(workspaceBody, bounds.x, bounds.y)
                            root.projectPortalBounds = Qt.rect(origin.x, origin.y, bounds.width, bounds.height)
                        }
                        function onSettingsEntryActivated(entry) { settingsWindow.entry = entry }
                    }

                    Loader {
                        anchors.fill: parent
                        visible: Shell.page === 2 || Shell.page === 3
                        active: root.startupReady && (Shell.datasetLoaded || Shell.trainingLoaded)
                        source: active ? "TrainingWorkflow.qml" : ""
                    }

                    Loader {
                        anchors.fill: parent
                        visible: Shell.page === 4
                        active: root.startupReady && Shell.inferLoaded
                        source: Shell.inferLoaded ? "PageInfer.qml" : ""
                    }

                    Loader {
                        id: toolsPageLoader
                        anchors.fill: parent
                        visible: Shell.page === 5
                        active: root.startupReady && Shell.toolsLoaded
                        source: Shell.toolsLoaded ? (Shell.client.openedWorkflow === "tools" ? "ToolsProductionWorkbench.qml" : "PageTools.qml") : ""
                    }

                    Connections {
                        target: Shell.client.openedWorkflow === "tools" ? toolsPageLoader.item : null
                        ignoreUnknownSignals: true
                        function onExportRequested(scope) {
                            if (Shell.client.openedCategory === "air") Shell.air.exportScope(scope)
                            else Shell.land.exportScope(scope)
                        }
                    }

                    // 陆战逐槽工作台（M6）：只有 category=land 的项目从状态条进入。
                    Loader {
                        anchors.fill: parent
                        visible: Shell.page === 6
                        active: root.startupReady && Shell.landLoaded && !Shell.client.patchProject && Shell.client.openedWorkflow !== "tools" && Shell.client.openedCategory === "land"
                        source: active ? "PageLand.qml" : ""
                    }

                    Loader {
                        id: projectWorkspaceLoader
                        anchors.fill: parent
                        visible: Shell.page === 7
                        active: root.startupReady && Shell.workspaceLoaded
                        source: Shell.workspaceLoaded ? "ProjectWorkspacePage.qml" : ""
                    }
                    Binding {
                        target: projectWorkspaceLoader.item
                        property: "modelEditor"
                        value: externalModelEditor
                        when: projectWorkspaceLoader.item !== null
                    }
                    Binding {
                        target: projectWorkspaceLoader.item
                        property: "landingArrival"
                        value: root.landingArrival
                        when: projectWorkspaceLoader.item !== null
                    }
                    Binding {
                        target: projectWorkspaceLoader.item
                        property: "waveSurfaceVisible"
                        value: !quitDialog.visible && !settingsWindow.visible && !Shell.projectWizard.active
                        when: projectWorkspaceLoader.item !== null
                    }

                    Loader {
                        anchors.fill: parent
                        visible: Shell.page === 8
                        active: root.startupReady && Shell.airLoaded && !Shell.client.patchProject && Shell.client.openedWorkflow !== "tools" && Shell.client.openedCategory === "air"
                        source: active ? "PageAir.qml" : ""
                    }

                    Loader {
                        anchors.fill: parent
                        visible: Shell.page === 9
                        active: root.startupReady && Shell.packagingLoaded
                        source: Shell.packagingLoaded ? "PagePackaging.qml" : ""
                    }

                    // 惰性：与 07 共用 packagingLoaded（校验/构建都依赖同一 pack 控制器）
                    Loader {
                        objectName: "pageBuildLoader"
                        anchors.fill: parent
                        visible: Shell.page === 11
                        active: root.startupReady && Shell.packagingLoaded && Shell.page === 11
                        source: active ? "PageBuild.qml" : ""
                    }

                    Loader {
                        id: voiceToolsLoader
                        objectName: "voiceToolsLoader"
                        anchors.fill: parent
                        visible: Shell.page === 10
                        active: root.startupReady && Shell.voiceToolsLoaded
                        source: active ? "PageVoiceTools.qml" : ""
                    }

                    // 分块过场层（M4.1-C）：盖在页面之上；fade 模式自身不可见。
                    PageFxLayer {
                        anchors.fill: parent
                    }
                }
            }
            SettingsWindow {
                id: settingsWindow
                anchors.fill: parent
                hostWindow: root
            }
            Rectangle {
                id: projectPortal
                readonly property real expansion: root.portalReturning ? 1 - root.portalProgress : root.portalProgress
                x: root.projectPortalBounds.x * (1 - expansion)
                y: root.projectPortalBounds.y * (1 - expansion)
                width: root.projectPortalBounds.width + (workspaceBody.width - root.projectPortalBounds.width) * expansion
                height: root.projectPortalBounds.height + (workspaceBody.height - root.projectPortalBounds.height) * expansion
                radius: 13 * (1 - expansion)
                color: Shell.theme.tint
                border.width: 1
                border.color: Shell.theme.borderStrong
                opacity: root.portalReturning ? 0.86 * (1 - Math.max(0, (root.portalProgress - 0.35) / 0.65))
                       : 1 - Math.max(0, (root.portalProgress - 0.28) / 0.72)
                visible: portalAnimation.running
                enabled: false
                z: 25
            }
            Item {
                id: startupStage
                anchors.fill: parent
                visible: root.startupProgress < 1 && !root.startupFinishHard
                enabled: false
                z: 30
                Rectangle {
                    anchors.fill: parent
                    color: Shell.theme.bg
                    opacity: 1 - root.startupProgress
                }
                Column {
                    id: startupIdentity
                    anchors.centerIn: parent
                    spacing: Shell.theme.spaceMd
                    opacity: 1 - root.startupProgress
                    transform: Translate { y: -8 * root.startupProgress }
                    WaveVLogo {
                        id: startupMark
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: Math.max(86, Math.min(201, Math.round(startupStage.width * 0.16)))
                        height: width
                        ink: Shell.theme.accentText
                        onPresentationFinished: root.startupMinimumElapsed = true
                    }
                    Text {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: "Vocalis Studio"
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontDisplay
                        font.weight: Font.DemiBold
                    }
                    Text {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: Shell.client.stateLabel
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                }
            }
        }

        // ---- 底部状态条（参考 3.4）：状态/当前阶段/FPS/设置与工具台入口 ----
        StatusBar {
            visible: root.startupReady; enabled: !settingsWindow.visible
            confirmHome: root.confirmCurrentWorkspaceLeave
        }
    }

    // Existing migration panel is reached through project management, not voice tools.
    Popup {
        id: projectMigrationHost
        objectName: "projectMigrationHost"
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(980, root.width - 48)
        height: Math.min(650, root.height - 80)
        padding: Shell.theme.spaceMd
        closePolicy: Popup.NoAutoClose
        property bool closeWhenDone: false
        function requestClose() {
            Shell.tools.migrationConfirm(false)
            if (Shell.tools.migrationRunning || Shell.workspaceSwitching) {
                closeWhenDone = true
                Shell.finishMigrationDialog()
            } else {
                closeWhenDone = false
                Shell.finishMigrationDialog()
                close()
            }
        }
        function finishPendingClose() {
            if (closeWhenDone && !Shell.tools.migrationRunning && !Shell.workspaceSwitching) {
                closeWhenDone = false
                Shell.finishMigrationDialog()
                close()
            }
        }
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            RowLayout {
                Layout.fillWidth: true
                Text {
                    Layout.fillWidth: true
                    text: I18n.language !== "" ? I18n.text("tools.tab.migrate") : ""
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontTitle
                    font.weight: Font.DemiBold
                }
                FxButton {
                    objectName: "projectMigrationClose"
                    label: I18n.homeClose
                    onActivated: projectMigrationHost.requestClose()
                }
            }
            Flickable {
                id: migrationScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                contentWidth: width
                contentHeight: migrationPanel.height
                ScrollBar.vertical: VScrollBar { }
                Loader {
                    id: migrationPanel
                    width: migrationScroll.width
                    height: item ? item.implicitHeight : 0
                    // Do not create a second video player or the retired manual tool.
                    active: projectMigrationHost.opened
                    sourceComponent: ToolsHub { migrationOnly: true }
                }
            }
        }
        Shortcut {
            sequence: "Esc"
            enabled: projectMigrationHost.opened && !migrationConfirmation.opened
            onActivated: projectMigrationHost.requestClose()
        }
        Connections {
            target: Shell.tools
            function onStateChanged() { projectMigrationHost.finishPendingClose() }
        }
        Connections {
            target: Shell
            function onWorkspaceChanged() { projectMigrationHost.finishPendingClose() }
            function onMigrationOpenRequested(source, recovery) {
                if (!projectMigrationHost.opened) {
                    projectMigrationHost.closeWhenDone = false
                    projectMigrationHost.open()
                }
            }
        }
    }
    Popup {
        id: migrationConfirmation
        objectName: "projectMigrationConfirmation"
        visible: projectMigrationHost.opened && Shell.tools.migrationConfirmationVisible
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(620, root.width - 80)
        closePolicy: Popup.CloseOnEscape
        onOpened: migrationConfirmCancel.forceActiveFocus()
        onClosed: Shell.tools.migrationConfirm(false)
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            Text {
                Layout.fillWidth: true
                text: Shell.tools.migrationConfirmationText
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.WrapAnywhere
            }
            RowLayout {
                Item { Layout.fillWidth: true }
                FxButton {
                    id: migrationConfirmCancel
                    objectName: "projectMigrationConfirmCancel"
                    label: I18n.language !== "" ? I18n.text("common.cancel") : ""
                    onActivated: Shell.tools.migrationConfirm(false)
                }
                FxButton {
                    objectName: "projectMigrationConfirmApply"
                    label: I18n.language !== "" ? I18n.text("tools.migration.execute") : ""
                    onActivated: Shell.tools.migrationConfirm(true)
                }
            }
        }
    }

    ProjectCreationPopup { }
    ExternalModelPopup { id: externalModelEditor }

    // ---- 8 向缩放边（M5-shell）：隐形 MouseArea 垫在页面之上（z=100），按下即
    // startSystemResize 系统级缩放；最大化时禁用。边 4px / 角 12px。 ----
    component ResizeEdge: MouseArea {
        property int edges: 0
        z: 100
        enabled: root.visibility !== Window.Maximized
        onPressed: root.startSystemResize(edges)
    }

    ResizeEdge {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: 4
        edges: Qt.TopEdge
        cursorShape: Qt.SizeVerCursor
    }
    ResizeEdge {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 4
        edges: Qt.BottomEdge
        cursorShape: Qt.SizeVerCursor
    }
    ResizeEdge {
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: 4
        edges: Qt.LeftEdge
        cursorShape: Qt.SizeHorCursor
    }
    ResizeEdge {
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: 4
        edges: Qt.RightEdge
        cursorShape: Qt.SizeHorCursor
    }
    ResizeEdge {
        anchors.left: parent.left
        anchors.top: parent.top
        width: 12
        height: 12
        edges: Qt.TopEdge | Qt.LeftEdge
        cursorShape: Qt.SizeFDiagCursor
    }
    ResizeEdge {
        anchors.right: parent.right
        anchors.top: parent.top
        width: 12
        height: 12
        edges: Qt.TopEdge | Qt.RightEdge
        cursorShape: Qt.SizeBDiagCursor
    }
    ResizeEdge {
        anchors.left: parent.left
        anchors.bottom: parent.bottom
        width: 12
        height: 12
        edges: Qt.BottomEdge | Qt.LeftEdge
        cursorShape: Qt.SizeBDiagCursor
    }
    ResizeEdge {
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        width: 12
        height: 12
        edges: Qt.BottomEdge | Qt.RightEdge
        cursorShape: Qt.SizeFDiagCursor
    }

    // Settings navigation uses the existing controller close/save guard.
    Connections {
        target: Shell
        function onSettingsOpenRequested() { settingsWindow.open() }
    }
    ProjectLocationDialogs { client: Shell.client }
    PreparationRemedyDialog { id: preparationRemedy }
    AuthorWindow { hostWindow: root }
    property var audioDeskWindow: null
    Component { id: audioDeskComponent; AudioDeskWindow { hostWindow: root } }
    Connections {
        target: Shell.audioDesk
        function onOpenRequested() {
            if (!root.audioDeskWindow)
                root.audioDeskWindow = audioDeskComponent.createObject(root)
            if (root.audioDeskWindow) root.audioDeskWindow.present()
        }
    }
    property var videoDownloadWindow: null
    Component { id: videoDownloadComponent; VideoDownloadWindow { hostWindow: root } }
    Connections {
        target: Shell.videoDownload
        function onOpenRequested() {
            if (!root.videoDownloadWindow)
                root.videoDownloadWindow = videoDownloadComponent.createObject(root)
            if (root.videoDownloadWindow) root.videoDownloadWindow.present()
        }
    }
    FocusScope {
        anchors.fill: parent
        z: 10000
        visible: Shell.author.windowHost.active
        focus: visible
        Rectangle { anchors.fill: parent; color: Shell.theme.bg; opacity: 0.7 }
        Image {
            anchors.fill: parent
            source: Shell.author.windowHost.backdropSource
            cache: false
            fillMode: Image.Stretch
        }
        Rectangle { anchors.fill: parent; color: Shell.theme.bg; opacity: 0.16 }
        MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons; onWheel: function(wheel) { wheel.accepted = true } }
        Keys.onPressed: function(event) { event.accepted = true }
    }
    Connections {
        target: Shell.manual
        function onOpenRequested() { preparationRemedy.open() }
        function onPreparationReady(identity) { preparationRemedy.close() }
        function onPreparationClosed() { preparationRemedy.close() }
    }
}
