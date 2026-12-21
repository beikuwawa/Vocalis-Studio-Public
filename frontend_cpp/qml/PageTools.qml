// 工具工作台：成品核对 / 空战成品分配 / 构建与验证；右栏 FMOD 工程 + 作者信息。
//
// 数据 / 门 / 文案全部来自 `Shell.pack`（PackController）：QML 只绑定已渲染字符串与布尔门，
// 零业务逻辑、零字符串拼接（docs/frontend_qml.md §3）。明细表复用控制器已有的
// issues / auditStats / issuePageText / selectedIssue 投影，缺字段不编造。
// 确认弹窗仍是同窗 Popup（单窗纪律，handoff §10.11-1）。
//
// 响应式：宽窗 ≥1100 保持两栏；窄窗 <1100 改为单列自适应、
// 整页纵向滚动，明细表在可用宽不足 620 时横向滚动。两套排布由 Loader 二选一实例化，
// objectName 不重复；宽窗结构与改前逐项一致（可像素对比）。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
// qmllint disable import
// Qt 6.7.3 的 qmltypes 把 FileDialog 同时登记在 QtQuick.Dialogs 与 QtQuick.Controls
// （Qt 侧重复登记），qmllint 对本行报 ambiguous type；运行时无碍。
import QtQuick.Dialogs
// qmllint enable import
import Vocalis 1.0

Item {
    id: page
    readonly property var pack: Shell.pack

    // 目录打开失败的就地提示（不动控制器的 errorLabel）
    property string directoryError: ""
    // 空战构建参数：stock = 保持蜂鸣器循环；no_loop = 关闭循环
    property string rwrBeepMode: "stock"
    // 构建日志默认收起（稿子主流程没有日志；既有日志能力保留在卡内可展开）
    property bool logExpanded: false
    // 窄窗断点：<1100 单列 + 整页纵向滚动；≥1100 保持原两栏
    readonly property bool narrowLayout: width < 1100

    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    // 只读投影
    readonly property bool auditKnown: page.pack.auditProgress >= 0
    readonly property bool auditAligned: page.pack.auditProgress >= 1
    readonly property bool auditHasIssues: page.pack.issues.count > 0
    readonly property var auditCells: page.pack.auditStats
    readonly property var distributionCells: page.pack.distributionStats
    readonly property string platformText: page.pack.platformOptions.length > page.pack.platformIndex
        ? page.pack.platformOptions[page.pack.platformIndex] : "—"
    readonly property string authorLine: Shell.author.title !== ""
        ? Shell.author.title : page.tr("author.card.untitled")
    readonly property string buildBadge: page.pack.building
        ? (page.pack.jobText !== "" ? page.pack.jobText : page.tr("pack.job.running"))
        : page.pack.buildSucceeded ? page.tr("pack.redesign.success")
        : page.pack.errorLabel !== "" ? page.pack.errorLabel : ""
    // 空态文案：未核对 → 「尚未核对成品」；已对齐 → 对齐说明；有问题 → 文件对齐计数
    readonly property string auditEmptyText: !page.auditKnown ? page.pack.auditStateText
        : page.auditAligned ? page.pack.auditLeadText
        : page.pack.auditSummaryText

    function openIssueDirectory(row) {
        page.directoryError = ""
        if (row >= 0) page.pack.selectIssue(row)
        if (!Shell.openLocalPath(page.pack.selectedIssueDirectory()))
            page.directoryError = Shell.openPathError
    }

    FileDialog {
        id: fmodDialog
        title: Shell.pack.chooseButtonText
        nameFilters: [Shell.pack.fsproFilter]
        onAccepted: Shell.pack.chooseProject(selectedFile)
    }

    // 确认弹窗（素材同步 / 空战分配共用一处）：确认动作回 C++，界面不保存签名。
    Popup {
        id: confirmPopup
        visible: page.visible && Shell.pack.confirmVisible
        modal: true
        dim: true
        anchors.centerIn: Overlay.overlay
        width: Shell.pack.confirmIsLandMissing
            ? Math.min(760, Overlay.overlay.width - 48) : 460
        focus: Shell.pack.confirmIsLandMissing
        closePolicy: Shell.pack.confirmIsLandMissing ? Popup.CloseOnEscape : Popup.NoAutoClose
        onOpened: { if (Shell.pack.confirmIsLandMissing) toolCancelButton.forceActiveFocus() }
        onClosed: { if (page.visible || Shell.pack.confirmIsLandMissing) Shell.pack.cancelConfirm() }

        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }

        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd

            Text {
                text: Shell.pack.confirmTitle
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                Layout.fillWidth: true
            }
            Text {
                text: Shell.pack.confirmText
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
            Text {
                text: Shell.pack.confirmSummary
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Item { Layout.fillWidth: true }
                FxButton {
                    id: toolCancelButton
                    label: Shell.pack.confirmCancelText
                    onActivated: Shell.pack.cancelConfirm()
                }
                FxButton {
                    visible: Shell.pack.confirmIsLandMissing
                    label: Shell.pack.confirmEmptyText
                    onActivated: Shell.pack.acceptLandMissingEmpty()
                }
                FxButton {
                    label: Shell.pack.confirmAcceptText
                    mode: 3
                    onActivated: Shell.pack.acceptConfirm()
                }
            }
        }
    }

    Connections {
        target: Shell.pack
        function onOpenDirectoryRequested(path) {
            page.directoryError = ""
            if (!Shell.openLocalPath(path)) page.directoryError = Shell.openPathError
        }
    }

    // 版式小件
    component Note: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        wrapMode: Text.Wrap
        lineHeight: 1.4
    }
    component MetaNote: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: 12
        wrapMode: Text.Wrap
        lineHeight: 1.45
    }
    // .card + .card-h：40px 卡头 + 1px 线 + 14/12 内边距
    component Card: Rectangle {
        id: card
        property string title: ""
        property string meta: ""
        property color metaColor: Shell.theme.textSecondary
        property bool bodyFill: false
        property real bodyPadH: 14
        property real bodyPadTop: 12
        property real bodyPadBottom: 12
        property real bodyGap: 10
        default property alias content: body.data
        Layout.fillWidth: true
        implicitHeight: cardColumn.implicitHeight
        radius: Shell.theme.radiusLg
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border
        ColumnLayout {
            id: cardColumn
            x: 0; y: 0
            width: parent.width
            height: card.bodyFill ? parent.height : implicitHeight
            spacing: 0
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                Text {
                    x: 14
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.max(0, card.width - 28)
                    text: card.title
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontCaption
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                Text {
                    anchors.right: parent.right
                    anchors.rightMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, Math.max(0, card.width * 0.55))
                    text: card.meta
                    textFormat: Text.PlainText
                    color: card.metaColor
                    font.pixelSize: Shell.theme.fontMicro
                    horizontalAlignment: Text.AlignRight
                    elide: Text.ElideRight
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    color: Shell.theme.border
                }
            }
            ColumnLayout {
                id: body
                Layout.fillWidth: true
                Layout.fillHeight: card.bodyFill
                Layout.leftMargin: card.bodyPadH
                Layout.rightMargin: card.bodyPadH
                Layout.topMargin: card.bodyPadTop
                Layout.bottomMargin: card.bodyPadBottom
                spacing: card.bodyGap
            }
        }
    }
    // .kv：11.5px 灰标签 + 右值（mono，超长中省略）
    component Kv: RowLayout {
        id: kv
        property string label: ""
        property string value: ""
        property bool monoValue: true
        Layout.fillWidth: true
        spacing: 12
        Text {
            text: kv.label
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            Layout.alignment: Qt.AlignVCenter
        }
        Item { Layout.fillWidth: true }
        Text {
            Layout.maximumWidth: Math.max(0, kv.width * 0.64)
            text: kv.value
            textFormat: Text.PlainText
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontCaption
            font.family: kv.monoValue ? "Consolas" : ""
            horizontalAlignment: Text.AlignRight
            elide: Text.ElideMiddle
            Layout.alignment: Qt.AlignVCenter
        }
    }
    // .badge2：20px / 10 圆角 / 10px 半粗 / 5px 圆点
    component Pill: Rectangle {
        id: pill
        property string text: ""
        property string kind: "neutral"   // done | bad | wait | neutral
        readonly property color toneColor: pill.kind === "done" ? Shell.theme.success
                                         : pill.kind === "bad" ? Shell.theme.danger
                                         : pill.kind === "wait" ? Shell.theme.warning
                                         : Shell.theme.textSecondary
        visible: text !== ""
        implicitWidth: pillRow.implicitWidth + 16
        implicitHeight: 20
        radius: 10
        color: pill.kind === "done"
                   ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.success.r,
                                                          Shell.theme.success.g,
                                                          Shell.theme.success.b, 0.09))
             : pill.kind === "bad" ? Shell.theme.failureTint
             : pill.kind === "wait"
                   ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.warning.r,
                                                          Shell.theme.warning.g,
                                                          Shell.theme.warning.b, 0.10))
             : Shell.theme.surfaceAlt
        border.width: 1
        border.color: pill.kind === "done"
                          ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.success.r,
                                                                 Shell.theme.success.g,
                                                                 Shell.theme.success.b, 0.28))
                    : pill.kind === "bad" ? Shell.theme.failureBorder
                    : pill.kind === "wait"
                          ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.warning.r,
                                                                 Shell.theme.warning.g,
                                                                 Shell.theme.warning.b, 0.26))
                    : Shell.theme.border
        Row {
            id: pillRow
            anchors.centerIn: parent
            spacing: 5
            Rectangle {
                width: 5; height: 5; radius: 2.5
                color: pill.toneColor
                anchors.verticalCenter: parent.verticalCenter
            }
            Text {
                text: pill.text
                textFormat: Text.PlainText
                color: pill.toneColor
                font.pixelSize: 10
                font.weight: Font.DemiBold
                anchors.verticalCenter: parent.verticalCenter
            }
        }
    }

    // ======================= 各分区（宽窄两种排布共用同一份内容） =======================

    // 成品核对（进度 / 统计 / 明细表）
    component AuditSection: Card {
        id: auditSection
        property bool narrow: false
        objectName: "toolsAuditCard"
        Layout.fillWidth: true
        bodyFill: true
        bodyGap: 8
        title: Shell.pack.auditTitleText
        meta: Shell.pack.auditBadgeText
        FxStatStrip {
            objectName: "toolsAuditStats"
            cells: page.auditCells
        }
        // 进度条（未核对时 auditProgress < 0，不画）
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 6
            radius: 3
            visible: page.auditKnown
            color: Shell.theme.surfaceAlt
            Rectangle {
                width: Math.max(0, Math.min(parent.width,
                                           parent.width * page.pack.auditProgress))
                height: parent.height
                radius: 3
                color: page.auditAligned ? Shell.theme.success
                     : page.auditHasIssues ? Shell.theme.warning
                     : Shell.theme.accent
            }
        }
        Note {
            visible: Shell.pack.auditLeadText !== ""
            text: Shell.pack.auditLeadText
            color: page.auditAligned ? Shell.theme.textSecondary : Shell.theme.failure
        }
        FxBanner {
            Layout.fillWidth: true
            text: Shell.pack.auditBoundaryText
            tone: "warn"
        }
        // 明细控制：筛选 / 条数 / 翻页 / 打开所在目录
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            FxComboBox {
                Layout.preferredWidth: 128
                model: [page.tr("pack.page.issues_only"), page.tr("pack.page.show_all")]
                currentIndex: Shell.pack.auditModeIndex
                label: currentIndex >= 0 && currentIndex < model.length ? model[currentIndex] : ""
                accessibleName: page.tr("pack.page.result_filter")
                enabled: !Shell.pack.issueRowsBusy
                onActivated: function (index) { Shell.pack.setAuditMode(index) }
            }
            MetaNote {
                Layout.fillWidth: true
                visible: text !== ""
                text: Shell.pack.auditIssueText
                color: page.auditHasIssues ? Shell.theme.failure : Shell.theme.textSecondary
            }
            MetaNote {
                Layout.fillWidth: false
                text: Shell.pack.issuePageText
            }
            FxButton { compact: true; label: "‹"; enabled: Shell.pack.issueCanPrev; onActivated: Shell.pack.previousIssues(); Accessible.name: page.tr("land.page.prev") }
            FxButton { compact: true; label: "›"; enabled: Shell.pack.issueCanNext; onActivated: Shell.pack.nextIssues(); Accessible.name: page.tr("land.page.next") }
            FxButton {
                objectName: "toolsOpenIssueFolder"
                compact: true
                label: page.tr("pack.page.open_directory")
                enabled: Shell.pack.canOpenSelectedIssue
                onActivated: page.openIssueDirectory(Shell.pack.selectedIssue)
            }
        }
        // 明细表：宽窗沿用原表；窄窗套横向滚动（内容最小宽 620），列宽不为负。
        Loader {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 84
            visible: active
            active: !auditSection.narrow
            sourceComponent: wideAuditTableFrame
        }
        Loader {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 220
            visible: active
            active: auditSection.narrow
            sourceComponent: narrowAuditTableFrame
        }
        // 选中行详情（多行模板由控制器渲染）：只显示前两行，避免撑高卡片
        MetaNote {
            Layout.fillWidth: true
            visible: Shell.pack.selectedIssue >= 0 && Shell.pack.selectedIssueDetails !== ""
            text: Shell.pack.selectedIssueDetails
            maximumLineCount: 2
            elide: Text.ElideRight
            font.family: "Consolas"
        }
        Note {
            visible: Shell.pack.issueRowsError !== ""
            text: Shell.pack.issueRowsError
            color: Shell.theme.failure
        }
        FxButton {
            visible: Shell.pack.issueRowsError !== ""
            compact: true
            label: page.tr("settings.retry")
            enabled: !Shell.pack.issueRowsBusy
            onActivated: Shell.pack.reloadIssueRows()
        }
        Note { visible: text !== ""; text: page.directoryError; color: Shell.theme.failure }
    }

    // 空战成品分配（仅空战）
    component DistributionSection: Card {
        objectName: "toolsDistributionCard"
        visible: Shell.pack.distributionApplicable
        title: Shell.pack.distributionTitleText
        meta: Shell.pack.distributionNoteText
        Note { text: Shell.pack.distributionStateText }
        FxButton {
            label: qsTr("进入校对打包")
            enabled: Shell.pack.hasProject
            onActivated: Shell.setPage(11)
        }
    }

    // 构建与验证
    component BuildSection: Card {
        id: buildSection
        property bool narrow: false
        objectName: "toolsBuildCard"
        Layout.fillWidth: true
        bodyFill: true
        bodyGap: 0
        title: page.tr("pack.redesign.build_verify")
        meta: page.buildBadge
        ScrollView {
            id: toolsBuildScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ScrollBar.vertical: VScrollBar { compact: true; hoverEnabled: true; policy: ScrollBar.AsNeeded }
            ColumnLayout {
                width: toolsBuildScroll.availableWidth
                spacing: 8
                // 构建目标（控制器已渲染的字符串，缺字段不编造）
                Kv {
                    visible: Shell.pack.buildTargetValue !== ""
                    label: page.tr("pack.kv.target")
                    value: Shell.pack.buildTargetValue
                }
                MetaNote {
                    visible: Shell.pack.buildTargetValue === "" && Shell.pack.airProject
                    text: page.tr("pack.redesign.air_target")
                }
                // RWR 播报方式（空战构建参数）
                RowLayout {
                    Layout.fillWidth: true
                    visible: Shell.pack.distributionApplicable
                    spacing: 12
                    Text {
                        text: page.tr("pack.redesign.rwr")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.alignment: Qt.AlignVCenter
                    }
                    Item { Layout.fillWidth: true }
                    FxSegmented {
                        objectName: "toolsRwrMode"
                        labels: [page.tr("pack.redesign.rwr_stock"), page.tr("pack.redesign.rwr_no_loop")]
                        currentIndex: page.rwrBeepMode === "no_loop" ? 1 : 0
                        segWidth: 104
                        interactive: !Shell.pack.busy && Shell.pack.rwrNoLoopAvailable
                        Layout.alignment: Qt.AlignVCenter
                        onActivated: function (index) { page.rwrBeepMode = index === 1 ? "no_loop" : "stock" }
                    }
                }
                MetaNote {
                    visible: Shell.pack.distributionApplicable && !Shell.pack.rwrNoLoopAvailable
                    text: Shell.pack.rwrNoLoopReason
                }
                // 陆战素材告警 / 构建结果（既有能力）
                Note { visible: Shell.pack.landAssetWarningText !== ""; text: Shell.pack.landAssetWarningText; color: Shell.theme.warning }
                Note { visible: Shell.pack.landAssetBuildText !== ""; text: Shell.pack.landAssetBuildText }
                Note { text: Shell.pack.buildHintText }
                Note { visible: Shell.pack.blockerText !== "" && !Shell.pack.busy; text: Shell.pack.blockerText; color: Shell.theme.warning }
                Note { visible: Shell.pack.errorDetail !== "" && !Shell.pack.busy; text: Shell.pack.errorDetail }
                // 构建日志（既有能力；稿子主流程没有日志，默认收起、按需展开）
                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 120
                    visible: page.logExpanded
                    radius: Shell.theme.radiusSm
                    color: Shell.theme.surfaceAlt
                    Flickable {
                        anchors.fill: parent
                        anchors.margins: 10
                        clip: true
                        flickableDirection: Flickable.HorizontalAndVerticalFlick
                        boundsBehavior: Flickable.StopAtBounds
                        contentWidth: Math.max(width, logLabel.implicitWidth)
                        contentHeight: Math.max(height, logLabel.implicitHeight)
                        ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                        ScrollBar.horizontal: ScrollBar { policy: ScrollBar.AsNeeded }
                        Text {
                            id: logLabel
                            objectName: "toolsBuildLog"
                            text: Shell.pack.logText !== "" ? Shell.pack.logText : Shell.pack.logEmptyText
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: 11
                            font.family: "Consolas"
                            lineHeight: 1.7
                            wrapMode: Text.NoWrap
                        }
                    }
                }
            }
        }
        // 构建动作固定在卡底，避免被内滚区域藏起来
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            FxButton {
                compact: true
                mode: page.logExpanded ? 3 : Shell.appearance.buttonFx
                label: Shell.pack.logTitleText
                onActivated: page.logExpanded = !page.logExpanded
            }
            FxButton {
                tier: "footer"
                label: Shell.pack.syncButtonText
                enabled: Shell.pack.canSync
                onActivated: Shell.pack.syncPreview()
            }
            PrimaryButton {
                objectName: "toolsBuildButton"
                tier: "footer"
                label: Shell.pack.buildButtonText
                enabled: Shell.pack.building
                         || (Shell.pack.canBuild && !Shell.pack.busy
                             && (!Shell.pack.distributionApplicable
                                 || page.rwrBeepMode !== "no_loop"
                                 || Shell.pack.rwrNoLoopAvailable))
                onActivated: Shell.pack.buildOrCancel(
                    Shell.pack.distributionApplicable ? page.rwrBeepMode : "stock")
            }
            Item { Layout.fillWidth: true }
            Note {
                Layout.fillWidth: false
                visible: Shell.pack.jobText !== ""
                text: Shell.pack.jobText
                color: Shell.theme.accentText
            }
        }
    }

    // FMOD 工程
    component FmodSection: Card {
        id: fmodSection
        property bool narrow: false
        objectName: "toolsFmodCard"
        Layout.fillWidth: true
        bodyFill: true
        bodyGap: 10
        title: Shell.pack.fmodTitleText
        MetaNote {
            visible: Shell.pack.debugHintText !== ""
            text: Shell.pack.debugHintText
        }
        Kv { label: page.tr("pack.kv.fmod_exe"); value: Shell.pack.fmodExecutableValue }
        Kv {
            visible: Shell.pack.fmodVersionValue !== ""
            label: page.tr("pack.kv.version")
            value: Shell.pack.fmodVersionValue
        }
        Kv { label: page.tr("pack.kv.project"); value: Shell.pack.fmodProjectValue }
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            FxButton {
                label: Shell.pack.chooseButtonText
                enabled: Shell.pack.canChooseProject
                onActivated: fmodDialog.open()
            }
            FxButton {
                label: Shell.pack.debugButtonText
                enabled: Shell.pack.canDebug
                onActivated: Shell.pack.debugOpen()
            }
            Item { Layout.fillWidth: true }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Text {
                text: Shell.pack.platformLabelText
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                Layout.alignment: Qt.AlignVCenter
            }
            Item { Layout.fillWidth: true }
            FxSegmented {
                visible: Shell.pack.platformOptions.length <= 1
                labels: Shell.pack.platformOptions
                currentIndex: Shell.pack.platformIndex
                segWidth: 150
                interactive: false
                Layout.alignment: Qt.AlignVCenter
            }
            FxComboBox {
                visible: Shell.pack.platformOptions.length > 1
                Layout.preferredWidth: 190
                model: Shell.pack.platformOptions
                currentIndex: Shell.pack.platformIndex
                label: currentIndex >= 0 && currentIndex < model.length ? model[currentIndex] : ""
                accessibleName: Shell.pack.platformLabelText
                enabled: Shell.pack.canChooseProject && model.length > 1
                onActivated: function (index) { Shell.pack.selectPlatformAt(index) }
                Layout.alignment: Qt.AlignVCenter
            }
        }
        FxStatStrip { cells: Shell.pack.assetsStats }
        Note { visible: Shell.pack.assetsText !== ""; text: Shell.pack.assetsText }
        MetaNote { visible: Shell.pack.fmodMessageText !== ""; text: Shell.pack.fmodMessageText; color: Shell.theme.warning }
        Item { Layout.fillWidth: true; Layout.fillHeight: true }
        RowLayout {
            Layout.fillWidth: true
            FxButton {
                label: page.tr("pack.redesign.open_published")
                enabled: Shell.pack.publishedOutputPath !== ""
                onActivated: {
                    page.directoryError = ""
                    if (!Shell.openLocalPath(Shell.pack.publishedOutputPath))
                        page.directoryError = Shell.openPathError
                }
            }
            Item { Layout.fillWidth: true }
        }
        MetaNote { visible: page.directoryError !== ""; text: page.directoryError; color: Shell.theme.failure }
    }

    // 作者信息
    component AuthorSection: Card {
        objectName: "toolsAuthorCard"
        title: page.tr("pack.page.author_title")
        RowLayout {
            Layout.fillWidth: true
            spacing: 11
            Rectangle {
                Layout.preferredWidth: 36
                Layout.preferredHeight: 36
                radius: 18
                color: Shell.theme.surfaceAlt
                border.width: 1
                border.color: Shell.theme.border
                Text {
                    anchors.centerIn: parent
                    text: Shell.author.hasWork ? page.authorLine.slice(0, 1) : ""
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontCaption
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Text {
                    Layout.fillWidth: true
                    text: page.authorLine
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 12
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                MetaNote {
                    Layout.fillWidth: true
                    text: page.tr("pack.page.author_hint")
                    maximumLineCount: 2
                    elide: Text.ElideRight
                }
            }
            FxButton {
                label: page.tr("author.open")
                enabled: !Shell.author.busy
                onActivated: Shell.author.requestOpen()
            }
        }
    }

    // 明细表行（表头 + 行 + 空态）：宽/窄两种表框共用，只有当前激活的一份被实例化。
    component AuditRows: ColumnLayout {
        spacing: 0
        // 表头
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 24
            color: Shell.theme.surfaceAlt
            radius: Shell.theme.radiusSm
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 10
                anchors.rightMargin: 10
                spacing: 10
                Text { Layout.preferredWidth: 76; text: page.tr("pack.page.status"); color: Shell.theme.textSecondary; font.pixelSize: 10; elide: Text.ElideRight }
                Text { Layout.preferredWidth: 230; text: page.tr("pack.page.trigger"); color: Shell.theme.textSecondary; font.pixelSize: 10; elide: Text.ElideRight }
                Text { Layout.fillWidth: true; text: page.tr("tools.manual.kv.reason"); color: Shell.theme.textSecondary; font.pixelSize: 10; elide: Text.ElideRight }
                Item { Layout.preferredWidth: 92 }
            }
        }
        ListView {
            id: auditList
            objectName: "toolsAuditTable"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            focus: true
            activeFocusOnTab: true
            enabled: !Shell.pack.issueRowsBusy
            model: Shell.pack.issues
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
            Keys.onPressed: function (event) {
                if (event.key === Qt.Key_Down && Shell.pack.issues.count > 0) {
                    const row = Math.min(Shell.pack.issues.count - 1, Shell.pack.selectedIssue + 1)
                    Shell.pack.selectIssue(row); auditList.positionViewAtIndex(row, ListView.Contain); event.accepted = true
                } else if (event.key === Qt.Key_Up && Shell.pack.issues.count > 0) {
                    const row = Math.max(0, Shell.pack.selectedIssue - 1)
                    Shell.pack.selectIssue(row); auditList.positionViewAtIndex(row, ListView.Contain); event.accepted = true
                }
            }
            delegate: Rectangle {
                id: issueRow
                required property int index
                required property string trigger
                required property string filename
                required property string statusText
                required property string statusCode
                required property string messageText
                readonly property bool ok: statusCode === "ready"
                width: auditList.width
                height: 30
                color: index === Shell.pack.selectedIssue
                           ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.accent.r,
                                   Shell.theme.accent.g, Shell.theme.accent.b, 0.12))
                       : rowHover.hovered ? Shell.theme.surfaceAlt : "transparent"
                Accessible.role: Accessible.ListItem
                Accessible.name: issueRow.trigger
                Pill {
                    x: 10
                    anchors.verticalCenter: parent.verticalCenter
                    text: issueRow.statusText
                    kind: issueRow.ok ? "done" : "bad"
                }
                Text {
                    anchors.left: parent.left
                    anchors.leftMargin: 96
                    anchors.verticalCenter: parent.verticalCenter
                    width: 214
                    text: issueRow.trigger !== "" ? issueRow.trigger : issueRow.filename
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 11
                    font.family: "Consolas"
                    elide: Text.ElideMiddle
                }
                Text {
                    anchors.left: parent.left
                    anchors.leftMargin: 320
                    anchors.right: folderAction.left
                    anchors.rightMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    text: issueRow.messageText
                    textFormat: Text.PlainText
                    color: issueRow.ok ? Shell.theme.success : Shell.theme.failure
                    font.pixelSize: 10
                    elide: Text.ElideRight
                }
                // 行级补救入口：打开该条目的所在目录（控制器已有 selectedIssueDirectory）
                Item {
                    id: folderAction
                    anchors.right: parent.right
                    anchors.rightMargin: 8
                    anchors.verticalCenter: parent.verticalCenter
                    width: 78
                    height: parent.height
                    visible: !issueRow.ok
                    Text {
                        anchors.centerIn: parent
                        text: page.tr("pack.page.open_directory")
                        textFormat: Text.PlainText
                        color: folderHover.hovered ? Shell.theme.accentText : Shell.theme.textSecondary
                        font.pixelSize: 10
                        elide: Text.ElideRight
                    }
                    HoverHandler { id: folderHover }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: page.openIssueDirectory(issueRow.index)
                    }
                }
                HoverHandler { id: rowHover }
                MouseArea {
                    anchors.fill: parent
                    onClicked: {
                        auditList.forceActiveFocus()
                        Shell.pack.selectIssue(issueRow.index)
                    }
                }
            }
            // 友好空态（不是裸红字）
            ColumnLayout {
                anchors.centerIn: parent
                width: Math.max(0, parent.width - 48)
                spacing: 4
                visible: Shell.pack.issues.count === 0
                Text {
                    Layout.fillWidth: true
                    text: Shell.pack.issues.count === 0
                          && Shell.pack.issueRowsBusy
                          ? page.tr("settings.components.reading")
                          : page.auditEmptyText
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontCaption
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }
                Text {
                    Layout.fillWidth: true
                    visible: page.auditKnown && !page.auditHasIssues
                    text: page.tr("pack.audit.note")
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 12
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }
            }
        }
    }

    // 宽窗表框：与改前完全一致（1px 描边 + 1px 内边距）
    Component {
        id: wideAuditTableFrame
        Rectangle {
            radius: Shell.theme.radiusMd
            color: Shell.theme.surface
            border.width: 1
            border.color: Shell.theme.border
            AuditRows {
                anchors.fill: parent
                anchors.margins: 1
            }
        }
    }
    // 窄窗表框：可用宽不足 620 时整表横向滚动，列宽不出现负值
    Component {
        id: narrowAuditTableFrame
        Item {
            clip: true
            ScrollView {
                id: narrowTableScroll
                anchors.fill: parent
                clip: true
                contentWidth: Math.max(availableWidth, 620)
                contentHeight: availableHeight
                ScrollBar.horizontal.policy: ScrollBar.AsNeeded
                ScrollBar.vertical.policy: ScrollBar.AsNeeded
                Rectangle {
                    width: narrowTableScroll.contentWidth
                    height: narrowTableScroll.availableHeight
                    radius: Shell.theme.radiusMd
                    color: Shell.theme.surface
                    border.width: 1
                    border.color: Shell.theme.border
                    AuditRows {
                        anchors.fill: parent
                        anchors.margins: 1
                    }
                }
            }
        }
    }

    // ======================= 宽窗（≥1100）：原两栏，逐项保持 =======================
    Component {
        id: wideBody
        ColumnLayout {
            anchors.fill: parent
            anchors.leftMargin: 28
            anchors.rightMargin: 28
            anchors.topMargin: 20
            anchors.bottomMargin: 18
            spacing: 14

            PageHeader {
                kicker: Shell.pack.projectName
                title: I18n.navTools
                subtitle: Shell.pack.stepsText
                secondaryLabel: I18n.audioReload
                secondaryEnabled: Shell.pack.hasProject
                secondaryObjectName: "toolsRefreshButton"
                primaryLabel: Shell.pack.auditButtonText
                primaryEnabled: Shell.pack.canAudit
                primaryObjectName: "toolsAuditButton"
                onSecondaryTriggered: Shell.pack.refresh()
                onPrimaryTriggered: Shell.pack.runAudit()
            }

            FailureBar {
                visible: Shell.pack.errorLabel !== ""
                text: Shell.pack.errorLabel
            }

            RowLayout {
                id: wideMainBody
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 14

                // 左栏：成品核对 / 空战分配 / 构建与验证
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: 12
                    AuditSection {
                        narrow: false
                        Layout.preferredHeight: 372
                        Layout.minimumHeight: 240
                    }
                    DistributionSection { }
                    BuildSection {
                        narrow: false
                        Layout.fillHeight: true
                        Layout.minimumHeight: 120
                    }
                }

                // 右栏：FMOD 工程 / 作者信息
                ColumnLayout {
                    Layout.preferredWidth: Math.max(360, Math.min(560, Math.round(wideMainBody.width * 0.37)))
                    Layout.minimumWidth: 360
                    Layout.maximumWidth: 600
                    Layout.fillHeight: true
                    spacing: 12
                    FmodSection {
                        narrow: false
                        Layout.fillHeight: true
                    }
                    AuthorSection { }
                }
            }
        }
    }

    // ======================= 窄窗（<1100）：单列 + 整页纵向滚动 =======================
    Component {
        id: narrowBody
        ScrollView {
            id: narrowScroll
            anchors.fill: parent
            anchors.leftMargin: 20
            anchors.rightMargin: 20
            anchors.topMargin: 14
            anchors.bottomMargin: 14
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }

            ColumnLayout {
                width: narrowScroll.availableWidth
                spacing: 12

                PageHeader {
                    kicker: Shell.pack.projectName
                    title: I18n.navTools
                    subtitle: Shell.pack.stepsText
                    secondaryLabel: I18n.audioReload
                    secondaryEnabled: Shell.pack.hasProject
                    secondaryObjectName: "toolsRefreshButton"
                    primaryLabel: Shell.pack.auditButtonText
                    primaryEnabled: Shell.pack.canAudit
                    primaryObjectName: "toolsAuditButton"
                    onSecondaryTriggered: Shell.pack.refresh()
                    onPrimaryTriggered: Shell.pack.runAudit()
                }

                FailureBar {
                    visible: Shell.pack.errorLabel !== ""
                    text: Shell.pack.errorLabel
                }

                AuditSection {
                    narrow: true
                    Layout.preferredHeight: 460
                    Layout.minimumHeight: 320
                }
                DistributionSection { }
                BuildSection {
                    narrow: true
                    Layout.preferredHeight: 380
                    Layout.minimumHeight: 300
                }
                FmodSection {
                    narrow: true
                    Layout.preferredHeight: 560
                    Layout.minimumHeight: 460
                }
                AuthorSection { }
                Item { Layout.preferredHeight: 8 }
            }
        }
    }

    Rectangle { anchors.fill: parent; color: Shell.theme.bg; z: -1 }

    Loader {
        anchors.fill: parent
        active: !page.narrowLayout
        sourceComponent: wideBody
    }
    Loader {
        anchors.fill: parent
        active: page.narrowLayout
        sourceComponent: narrowBody
    }
}
