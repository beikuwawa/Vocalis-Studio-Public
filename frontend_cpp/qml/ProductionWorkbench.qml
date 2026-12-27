// 空陆战制作工作台：台词编辑、音轨和正式导出。
//
// 数据唯一入口是 `Shell.land`（LandController）：分组、行、计数、页码、空态与状态
// 文案全部由 C++ 出字，QML 只做绑定与动作转发（docs/frontend_qml.md §3 零 JS）。
// 台词表两处确认（覆盖 / 采用差异）走控制器状态，QML 不记文件 SHA。
import QtQuick
import QtQuick.Controls.Basic
// qmllint disable import
// Qt 6.7.3 的 qmltypes 把 FileDialog 同时登记在 QtQuick.Dialogs 与 QtQuick.Controls，
// 该行会被判 ambiguous type；运行时无碍（同 PageTools / PageHome 的写法）。
import QtQuick.Dialogs
// qmllint enable import
import QtQuick.Layouts
import QtQuick.Effects
import Vocalis 1.0

Item {
    id: page
    required property var controller
    readonly property bool showLandThreeColumn: controller.category === "land" && !controller.toolsWorkflow
    readonly property bool airProduction: controller.category === "air" && !controller.toolsWorkflow
    readonly property bool settingsVisible: productionSettingsPopup.visible || dialogs.scope.visible || tableActions.quickSync.visible
    readonly property bool softwareBackdrop: settingsVisible && GraphicsInfo.api === GraphicsInfo.Software
    layer.enabled: softwareBackdrop
    layer.smooth: true
    layer.textureSize: Qt.size(Math.max(1, Math.round(width / 4)), Math.max(1, Math.round(height / 4)))
    Rectangle {
        anchors.fill: parent
        z: -1
        visible: page.softwareBackdrop
        color: Shell.theme.bg
    }
    readonly property bool needsLandScope: visible && showLandThreeColumn && controller.loaded
                                           && !controller.landScopeConfirmed
    // 页头标题后的「制作中 X / 总数」badge（真实只读投影）
    readonly property string statusBadgeText: {
        if (airProduction) {
            const counts = controller.audioStateCounts
            if (counts.all === undefined) return ""
            return qsTr("制作中 %1 / %2").arg(counts.exported || 0).arg(counts.all)
        }
        const overview = controller.overviewAudioCounts
        if (overview.all === undefined) return ""
        return qsTr("制作中 %1 / %2").arg(overview.exported || 0).arg(overview.all)
    }
    implicitHeight: airProduction ? productionLayout.implicitHeight + productionLayout.anchors.topMargin
                                    + productionLayout.anchors.bottomMargin : 0
    onVisibleChanged: if (!visible) { productionSettingsPopup.close(); dialogs.scope.close(); tableActions.quickSync.close() }
    onNeedsLandScopeChanged: if (needsLandScope) dialogs.scope.open()
    Component.onCompleted: if (needsLandScope) dialogs.scope.open()
    onShowLandThreeColumnChanged: {
        if (controller && controller.category === "land" && !controller.toolsWorkflow)
            controller.setLandThreeColumnActive(showLandThreeColumn)
    }
    component PhaseRail: Rectangle {
        id: rail
        property bool active: false
        property real fraction: 0
        property color fillColor: Shell.theme.accent
        implicitHeight: 3
        radius: 2
        color: Shell.theme.surfaceAlt
        clip: true
        Rectangle {
            id: fill
            property real travel: 0
            width: rail.active && rail.fraction < 0 ? Math.max(18, rail.width * 0.28)
                                                     : rail.width * Math.max(0, rail.fraction)
            height: parent.height
            radius: 2
            color: rail.fillColor
            x: rail.active && rail.fraction < 0 && Shell.theme.animationsEnabled
               ? -width + (rail.width + width) * travel : 0
            NumberAnimation on travel {
                from: 0; to: 1
                duration: 1300
                loops: Animation.Infinite
                running: rail.visible && rail.active && rail.fraction < 0 && Shell.theme.animationsEnabled
            }
        }
    }

    Rectangle { anchors.fill: parent; color: Shell.theme.bg; z: -1 }
    ProductionDialogs { id: dialogs; anchors.fill: parent; controller: page.controller }
    BatchGenerationPopup { controller: page.controller }
    LyricsPresetPicker { anchors.fill: parent; controller: page.controller }
    readonly property bool choosingLyrics: tableActions.choosingLyrics

 
    Connections {
        target: Shell.client
        function onProjectOpened() { productionSettingsPopup.close(); tableActions.quickSync.close() }
    }

    Popup {
        id: productionSettingsPopup
        objectName: "airProductionSettingsPopup"
        property bool showingDebug: false
        property bool previouslyExpanded: false
        function showPanel(debug) {
            showingDebug = debug
            previouslyExpanded = debug ? debugPanel.expanded : processingPanel.processingOpen
            if (debug) debugPanel.expanded = true
            else processingPanel.processingOpen = true
            open()
        }
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(680, parent.width - 32)
        height: Math.min(parent.height - 48, showingDebug ? 640 : 580)
        padding: Shell.theme.spaceLg
        modal: true
        dim: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        Overlay.modal: Rectangle { color: "#30382c23" }
        enter: Transition {
            ParallelAnimation {
                NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Shell.theme.animationsEnabled ? Shell.theme.durationBase : 0 }
                NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: Shell.theme.animationsEnabled ? Shell.theme.durationBase : 0; easing.type: Easing.OutCubic }
            }
        }
        exit: Transition {
            NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Shell.theme.animationsEnabled ? Shell.theme.durationExitFast : 0 }
        }
        onClosed: {
            if (showingDebug) debugPanel.expanded = previouslyExpanded
            else processingPanel.processingOpen = previouslyExpanded
            if (page.visible)
                (showingDebug ? debugButton : processingButton).forceActiveFocus(Qt.PopupFocusReason)
        }
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            ScrollView {
                id: settingsScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                contentWidth: availableWidth
                contentHeight: settingsContent.implicitHeight
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                ColumnLayout {
                    id: settingsContent
                    width: Math.max(0, settingsScroll.availableWidth - Shell.theme.spaceSm)
                    ProjectAudioSettingsPanel {
                        id: processingPanel
                        objectName: "productionProcessingPanel"
                        Layout.fillWidth: true
                        visible: !productionSettingsPopup.showingDebug
                        combinedExport: true
                        productionMotion: true
                        onProcessingOpenChanged: if (!processingOpen && visible && productionSettingsPopup.opened)
                            productionSettingsPopup.close()
                    }
                    ProductionDebugPanel {
                        id: debugPanel
                        objectName: "productionDebugPanel"
                        Layout.fillWidth: true
                        visible: productionSettingsPopup.showingDebug
                        onExpandedChanged: if (!expanded && visible && productionSettingsPopup.opened)
                            productionSettingsPopup.close()
                    }
                }
            }
            FxButton {
                objectName: "airProductionSettingsClose"
                Layout.alignment: Qt.AlignRight
                compact: true
                label: I18n.language !== "" ? I18n.text("lyrics.selection.close") : ""
                onActivated: productionSettingsPopup.close()
            }
        }
    }


    ColumnLayout {
        id: productionLayout
        enabled: !page.showLandThreeColumn || page.controller.landScopeConfirmed
        layer.enabled: page.settingsVisible && !page.softwareBackdrop
        layer.effect: MultiEffect { blurEnabled: true; blur: 0.48; blurMax: 12 }
        anchors.fill: parent
        anchors.leftMargin: page.airProduction ? 28 : 18
        anchors.rightMargin: page.airProduction ? 28 : 18
        anchors.topMargin: 10
        anchors.bottomMargin: 12
        spacing: 8
        // 返回链接与标题后 badge 都在 PageHeader 内（默认关闭，其它页零影响）
        PageHeader {
            Layout.fillWidth: true
            backLabel: "← " + qsTr("工作流")
            backObjectName: "productionBackToWorkflow"
            onBackTriggered: Shell.showProjectOverview()
            kicker: ""
            title: I18n.language !== "" ? I18n.text(page.controller.category === "air" ? "air.page.production" : "land.page.production") : ""
            subtitle: ""
            secondaryObjectName: "landProductionScope"
            secondaryLabel: !page.showLandThreeColumn ? "" : page.controller.landProductionGroups.length === 2
                            ? qsTr("制作范围 · 车组、无线电") : page.controller.landProductionGroups.includes("crew")
                            ? qsTr("制作范围 · 车组") : qsTr("制作范围 · 无线电")
            secondaryEnabled: page.controller.loaded && !page.controller.selectionLocked
            onSecondaryTriggered: dialogs.scope.open()
            badgeText: page.statusBadgeText
            badgeObjectName: "productionStatusBadge"
        }
        Rectangle {
            objectName: "productionModelHeader"
            Layout.fillWidth: true
            implicitHeight: Math.max(86, modelHeader.implicitHeight + 28)
            color: Shell.theme.surface
            border.color: Shell.theme.border
            radius: Shell.theme.radiusMd
            GridLayout {
                id: modelHeader
                x: 18; y: 14
                width: parent.width - 36
                // 5 列单行从 780 起（900 窄窗也不折行，避免顶部过高压缩下方两栏）
                readonly property bool wide: width >= 780
                columns: wide ? 5 : 3
                columnSpacing: modelHeader.wide ? 16 : 20
                rowSpacing: 12
                ColumnLayout {
                    Layout.row: 0
                    Layout.column: 0
                    Layout.fillWidth: true
                    Layout.minimumWidth: modelHeader.wide ? 180 : 0
                    Layout.preferredWidth: modelHeader.wide ? 300 : 1
                    spacing: 5
                    Text {
                        text: I18n.text("production.model.current")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6
                        Text {
                            objectName: "productionModelCombination"
                            Layout.fillWidth: true
                            Layout.maximumWidth: configureModelLink.visible ? implicitWidth : Infinity
                            text: Shell.infer.productionModelLabel
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontBody
                            font.weight: Font.DemiBold
                            wrapMode: modelHeader.wide ? Text.NoWrap : Text.Wrap
                            maximumLineCount: modelHeader.wide ? 1 : 2
                            elide: Text.ElideRight
                            ToolTip.visible: modelNameHover.hovered && truncated
                            ToolTip.text: text
                            HoverHandler { id: modelNameHover }
                        }
                        Text {
                            id: configureModelLink
                            objectName: "productionModelConfigureLink"
                            visible: Shell.infer.productionModelMissing
                            enabled: visible && !Shell.infer.externalModelBusy
                            text: I18n.text("production.model.configure_link")
                            color: Shell.theme.accent
                            font.pixelSize: Shell.theme.fontBody
                            font.underline: true
                            activeFocusOnTab: true
                            Accessible.role: Accessible.Link
                            Accessible.name: text
                            function activate() { if (enabled) Shell.externalModelRequested(false) }
                            Accessible.onPressAction: activate()
                            Keys.onReturnPressed: activate()
                            Keys.onEnterPressed: activate()
                            Keys.onSpacePressed: activate()
                            TapHandler { onTapped: configureModelLink.activate() }
                            HoverHandler { cursorShape: Qt.PointingHandCursor }
                        }
                        Item { visible: configureModelLink.visible; Layout.fillWidth: true }
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: text !== ""
                        text: Shell.infer.modelSelection.external && Shell.infer.modelSelection.external.configured
                              ? Shell.infer.modelSelectionError : ""
                        textFormat: Text.PlainText
                        color: Shell.theme.failure
                        font.pixelSize: Shell.theme.fontCaption
                        wrapMode: Text.Wrap
                    }
                }
                ColumnLayout {
                    id: sessionStages
                    objectName: "productionSessionStages"
                    Layout.row: modelHeader.wide ? 0 : 1
                    Layout.column: modelHeader.wide ? 4 : 0
                    Layout.columnSpan: modelHeader.wide ? 1 : 3
                    Layout.fillWidth: true
                    Layout.minimumWidth: modelHeader.wide ? 240 : 0
                    Layout.preferredWidth: modelHeader.wide ? 300 : 1
                    Layout.maximumWidth: 650
                    spacing: 4
                    readonly property bool ownsTask: page.controller.generationSpeakerId === Shell.infer.productionSpeakerId
                        && Shell.infer.sessionMatches && page.controller.generationTaskId !== ""
                        && page.controller.generationTaskId === Shell.infer.sessionTaskId
                    readonly property bool taskActive: ownsTask && page.controller.generationRunning
                    readonly property bool taskFailed: ownsTask && page.controller.generationPhase === "failed"
                    readonly property bool processSkipped: ownsTask && !page.controller.generationLoudnessEnabled
                    readonly property string phase: taskActive ? page.controller.generationPhase : ""
                    readonly property int currentStage: !taskActive ? (Shell.infer.sessionWarming ? 0 : -1)
                        : !processSkipped && ["processing", "saving"].indexOf(phase) >= 0 ? 2
                        : phase === "preparing_no_loudness" ? 1
                        : ["synthesis", "reference"].indexOf(phase) >= 0 ? 1 : 0
                    readonly property bool failed: taskFailed || Shell.infer.sessionState === "failed"
                        || Shell.infer.sessionState === "error"
                    readonly property bool available: !taskActive && Shell.infer.sessionReusable
                    readonly property bool running: taskActive || Shell.infer.sessionWarming
                    readonly property real fraction: taskActive ? page.controller.generationProgress : Shell.infer.sessionProgress
                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: childrenRect.height
                        spacing: 9
                        Text {
                            text: I18n.text("production.session.current")
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                        }
                        Repeater {
                            model: ["production.session.warmup", "production.session.generate", "production.session.process"]
                            delegate: Row {
                                required property int index
                                required property string modelData
                                spacing: 8
                                Text {
                                    text: "0" + (index + 1) + " " + I18n.text(index === 2 && sessionStages.processSkipped
                                          ? "production.session.process_skipped" : modelData)
                                    color: sessionStages.currentStage === index ? Shell.theme.accentText
                                         : sessionStages.available ? Shell.theme.success : Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontCaption
                                    font.weight: sessionStages.currentStage === index ? Font.DemiBold : Font.Normal
                                }
                                Text { visible: index < 2; text: "›"; color: Shell.theme.borderStrong; font.pixelSize: Shell.theme.fontCaption }
                            }
                        }
                    }
                    Text {
                        objectName: "productionPrewarmStatus"
                        Layout.fillWidth: true
                        text: sessionStages.taskActive || sessionStages.taskFailed ? page.controller.generationStageLabel
                              : sessionStages.available ? I18n.text(Shell.infer.sessionReused ? "production.session.reused" : "production.session.ready")
                              : Shell.infer.sessionLabel
                        textFormat: Text.PlainText
                        color: sessionStages.failed ? Shell.theme.danger : Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        wrapMode: Text.Wrap
                        ToolTip.visible: prewarmHover.hovered
                        ToolTip.text: sessionStages.ownsTask ? page.controller.generationLabel : Shell.infer.sessionHint
                        HoverHandler { id: prewarmHover }
                    }
                    PhaseRail {
                        objectName: "productionPrewarmProgress"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 3
                        active: sessionStages.running
                        fraction: sessionStages.available ? 1 : sessionStages.running ? sessionStages.fraction : 0
                        fillColor: sessionStages.failed ? Shell.theme.danger
                                   : sessionStages.available ? Shell.theme.success : Shell.theme.accent
                    }
                }
                ColumnLayout {
                    id: speakerGroup
                    readonly property var rows: Shell.infer.productionSpeakers
                    readonly property var names: rows.map(function(row) { return row.name })
                    Layout.row: 0
                    Layout.column: 1
                    Layout.preferredWidth: 140
                    Layout.maximumWidth: 140
                    Layout.minimumWidth: 140
                    Layout.alignment: Qt.AlignVCenter
                    spacing: 3
                    Text {
                        text: I18n.text("training.speaker")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                    FxComboBox {
                        id: productionSpeaker
                        objectName: "productionSpeakerSelector"
                        Layout.fillWidth: true
                        model: speakerGroup.names
                        currentIndex: speakerGroup.rows.findIndex(function(row) {
                            return row.id === Shell.infer.productionSpeakerId
                        })
                        label: currentIndex >= 0 ? speakerGroup.names[currentIndex] : ""
                        accessibleName: I18n.text("training.speaker")
                        elideOptions: true
                        motionEnabled: Shell.theme.animationsEnabled
                        enabled: !Shell.infer.productionSpeakerPending && !Shell.infer.shutdownPending
                                 && (!page.showLandThreeColumn || !page.controller.selectionLocked)
                                 && !(page.controller.generating && !page.controller.generateTaskId)
                                 && !Shell.infer.referenceManager.active
                        onActivated: function(index) {
                            Shell.infer.selectProductionSpeaker(speakerGroup.rows[index].id)
                        }
                    }
                }
                Rectangle {
                    visible: modelHeader.wide
                    Layout.row: 0
                    Layout.column: 2
                    Layout.preferredWidth: 1
                    Layout.preferredHeight: 37
                    Layout.alignment: Qt.AlignVCenter
                    color: Shell.theme.border
                }
                ColumnLayout {
                    objectName: "productionRandomControl"
                    Layout.row: 0
                    Layout.column: modelHeader.wide ? 3 : 2
                    Layout.preferredWidth: 160
                    Layout.maximumWidth: 200
                    Layout.alignment: Qt.AlignLeft | Qt.AlignVCenter
                    spacing: 4
                    RowLayout {
                        spacing: 8
                        Text {
                            text: I18n.text("production.random.keep")
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontBody
                        }
                        FxSwitch {
                            objectName: "productionKeepRandom"
                            accessibleName: I18n.text("production.random.keep")
                            checked: Shell.infer.productionKeepRandom
                            enabled: Shell.infer.productionRandomReady
                                     && (!checked || Shell.infer.canLockProductionSeed)
                            color: checked ? Shell.theme.accent : Shell.theme.surfaceAlt
                            animationDuration: Shell.theme.animationsEnabled ? Shell.theme.durationFast : 0
                            onToggled: function(on) { Shell.infer.setProductionKeepRandom(on) }
                            ToolTip.visible: randomHover.hovered && !enabled
                            ToolTip.text: Shell.infer.productionSeedLabel
                            HoverHandler { id: randomHover }
                        }
                    }
                    Text {
                        objectName: "productionCurrentSeed"
                        Layout.fillWidth: true
                        text: Shell.infer.productionSeedLabel
                        textFormat: Text.PlainText
                        color: Shell.infer.productionKeepRandom ? Shell.theme.textSecondary : Shell.theme.accentText
                        font.pixelSize: Shell.theme.fontCaption
                        wrapMode: Text.Wrap
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: text !== ""
                        text: Shell.infer.productionRandomError
                        textFormat: Text.PlainText
                        color: Shell.theme.danger
                        font.pixelSize: Shell.theme.fontCaption
                        wrapMode: Text.Wrap
                    }
                }
            }
        }
        // 顶部第二行：生成后处理 / GSV 调度台 半宽等宽按钮（30 高）
        RowLayout {
            Layout.fillWidth: true
            uniformCellSizes: true
            spacing: 8
            FxButton {
                id: processingButton
                objectName: "airProductionProcessingButton"
                Layout.fillWidth: true
                Layout.preferredHeight: 30
                tier: "header"
                elideLabel: true
                label: Shell.audioSettings.loaded ? Shell.audioSettings.processingSummary
                       : I18n.text("project.audio_settings.processing_title")
                onActivated: productionSettingsPopup.showPanel(false)
            }
            FxButton {
                id: debugButton
                objectName: "airProductionDebugButton"
                Layout.fillWidth: true
                Layout.preferredHeight: 30
                tier: "header"
                elideLabel: true
                label: I18n.language !== "" ? I18n.text("production.debug.title") : ""
                onActivated: productionSettingsPopup.showPanel(true)
            }
        }
        FailureBar {
            objectName: "productionStoreError"
            visible: page.controller.errorLabel !== "" && page.controller.textSaveError === ""
            text: page.controller.errorLabel
            actionLabel: page.controller.storeReadFailed ? I18n.text("settings.retry") : ""
            actionEnabled: !page.controller.selectionLocked
            onActionTriggered: page.controller.reload()
        }
        Text {
            objectName: "productionGenerationHint"
            Layout.fillWidth: true
            visible: !page.controller.toolsWorkflow && text.length > 0
            text: page.controller.airGenerationRestriction || Shell.infer.productionGenerationHint
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            font.pixelSize: Shell.theme.fontCaption
            color: Shell.theme.textSecondary
        }
        FailureBar {
            objectName: "productionTextSaveError"
            visible: page.controller.textSaveError !== ""
            text: page.controller.textSaveError
            actionLabel: I18n.text("settings.retry")
            actionEnabled: page.controller.canSaveText
            onActionTriggered: page.controller.retryTextSave()
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Text {
                visible: page.showLandThreeColumn
                text: I18n.language ? I18n.text("production.land_lines") : ""
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.DemiBold
            }
            Text {
                visible: page.airProduction
                text: qsTr("空战台词制作")
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.DemiBold
            }
            FxComboBox {
                visible: page.controller.category === "air"
                Layout.preferredWidth: page.controller.language === "ru" ? 166 : 132
                objectName: "productionLanguage"
                readonly property var codes: ["zh", "jp", "en", "ru"]
                model: codes.map(code => I18n.text("air.language." + code))
                currentIndex: codes.indexOf(page.controller.language)
                label: currentIndex < 0 ? page.controller.language : model[currentIndex]
                accessibleName: I18n.text("project.workspace.language")
                enabled: !page.controller.selectionLocked && !page.controller.busy
                onActivated: function(index) { page.controller.setLanguage(codes[index]) }
            }
            ProductionTableActions {
                id: tableActions
                controller: page.controller
                productionDialogs: dialogs
            }
            FxTextField {
                id: queryField
                objectName: "landQueryField"
                Connections {
                    target: page.controller
                    function onAirQueryCleared() { queryField.clear() }
                }
                Layout.fillWidth: true
                visible: !page.showLandThreeColumn && !page.airProduction
                placeholderText: I18n.language !== "" ? I18n.text("land.search") : ""
                enabled: !page.controller.selectionLocked
                onAccepted: page.controller.setQuery(text)
                onEditingFinished: page.controller.setQuery(text)
            }
            Text {
                objectName: "landArtillerySyncStatus"
                Layout.fillWidth: true
                visible: page.showLandThreeColumn || page.airProduction
                text: page.showLandThreeColumn && page.controller.landProductionGroups.includes("crew") ? page.controller.trackSyncStatus : ""
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                elide: Text.ElideRight
            }
            FxButton {
                objectName: "productionAudioDesk"
                label: qsTr("音频调度台")
                tier: "header"
                visible: page.airProduction || page.showLandThreeColumn
                enabled: page.controller.hasSession
                onActivated: Shell.audioDesk.open()
            }
            BatchGenerationControls {
                visible: page.showLandThreeColumn
                controller: page.controller
            }
            FxButton {
                objectName: "landExportButton"
                tier: "header"
                label: I18n.language !== "" ? I18n.text("land.export.button") : ""
                enabled: page.controller.hasSession && !page.controller.exportBusy && !page.controller.exporting
                onActivated: page.controller.generateExport()
            }
        }
        Text {
            objectName: "productionExportStatus"
            Layout.fillWidth: true
            visible: text !== ""
            text: page.controller.exportStatus
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            elide: Text.ElideRight
            ToolTip.visible: truncated && exportHover.hovered
            ToolTip.text: text
            HoverHandler { id: exportHover }
        }
        // 当前台词表/路径在左栏卡头，批次控件在右栏卡头

        Loader {
            id: landBLoader
            enabled: !page.showLandThreeColumn || !Shell.infer.productionSpeakerPending
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: visible ? 210 : 0
            visible: page.showLandThreeColumn
            active: visible || item !== null
            sourceComponent: LandThreeColumnPreview {
                controller: page.controller
                choosingLyrics: page.choosingLyrics
                rowGenerationRail: Component {
                    PhaseRail {
                        active: page.controller.generationRunning
                        fraction: page.controller.generationProgress
                    }
                }
                onImportRequested: dialogs.openSelectedSlotAudio()
                onCopyRequested: dialogs.copyAudio.open()
            }
        }

        Loader {
            id: tableArea
            Layout.fillWidth: true
            Layout.fillHeight: true
            // 两栏撑满到状态条上方：不把内容隐式高度当作最小高度，列表/左栏各自滚动或伸展
            Layout.minimumHeight: 0
            Layout.topMargin: 12
            active: page.airProduction
            visible: active
            sourceComponent: AirProductionDesk {
                controller: page.controller
                productionDialogs: dialogs
                choosingLyrics: page.choosingLyrics
            }
        }
        // 空战完成度信息在右栏卡脚；陆战保留底部整行
        RowLayout {
            visible: !page.airProduction && !page.showLandThreeColumn
            Layout.fillWidth: true
            spacing: 8
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Text { Layout.fillWidth: true; text: page.controller.countsLabel; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: 11; elide: Text.ElideRight }
                Text { Layout.fillWidth: true; visible: text !== ""; text: page.controller.completionLabel; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: 11; wrapMode: Text.Wrap }
                Text {
                    Layout.fillWidth: true
                    visible: text !== ""
                    text: page.controller.completionDetail
                    textFormat: Text.PlainText
                    color: Shell.theme.warning
                    font.pixelSize: 11
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    ToolTip.visible: completionHover.hovered
                    ToolTip.text: text
                    HoverHandler { id: completionHover }
                }
            }
            FxButton {
                objectName: page.airProduction ? "" : "productionCompletionRefresh"
                tier: "footer"
                enabled: page.controller.completionCanRefresh
                label: I18n.language !== "" ? I18n.text("settings.refresh") : ""
                onActivated: page.controller.refreshCompletedFiles()
            }
        }
    }
}
