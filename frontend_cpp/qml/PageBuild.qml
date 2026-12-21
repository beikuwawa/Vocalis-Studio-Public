// 由 PagePackaging.qml 拆分

import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: page
    readonly property var pack: Shell.pack
    readonly property bool toolProject: Shell.client.openedWorkflow === "tools" && !Shell.client.patchProject
    readonly property int sideWidth: Math.max(340, Math.min(480, Math.round(body.width * 0.34)))
    property string directoryError: ""
    property string rwrBeepMode: "stock"
    property bool fmodExpanded: false
    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    // 数据投影（只读）
    readonly property bool auditKnown: pack.auditProgress >= 0
    readonly property bool auditAligned: pack.auditStatus === "passed"
    readonly property bool auditHasIssues: pack.auditIssueText !== ""
    readonly property var auditCells: pack.auditStats
    readonly property var bankCandidates: pack.completedBankCandidates ? pack.completedBankCandidates : []
    readonly property string publishedRoot: pack.publishedOutputPath
    readonly property string stageTitle: page.tr("project.workspace.canvas.station.build")
    readonly property string auditBadgeText: pack.auditBadgeText
    readonly property string auditBadgeKind: page.auditAligned ? "done"
                                            : page.auditHasIssues ? "bad"
                                            : pack.busy ? "on" : "neutral"
    readonly property string buildBadgeText: pack.building ? (pack.jobText !== "" ? pack.jobText : page.tr("pack.job.running"))
                                            : pack.buildSucceeded ? page.tr("pack.redesign.success")
                                            : pack.errorLabel !== "" ? pack.errorLabel
                                            : pack.canBuild ? qsTr("已解锁") : qsTr("未解锁")
    readonly property string buildBadgeKind: pack.buildSucceeded ? "done"
                                            : (pack.errorLabel !== "" || page.auditHasIssues) ? "bad"
                                            : pack.building || pack.canBuild ? "on" : "wait"
    readonly property string platformText: pack.platformOptions.length > pack.platformIndex
        ? pack.platformOptions[pack.platformIndex] : "—"

    Connections {
        target: page.pack
        function onSessionChanged() {
            if (!page.pack.hasProject) page.rwrBeepMode = "stock"
            if (page.pack.landAssetWarningText === "") landAssetWarnings.expanded = false
        }
    }
    Connections {
        target: page.pack
        function onOpenDirectoryRequested(path) {
            page.directoryError = ""
            if (!Shell.openLocalPath(path)) page.directoryError = Shell.openPathError
        }
    }

    Rectangle { anchors.fill: parent; color: Shell.theme.bg; z: -1 }

    function cellValue(cells, index) {
        return cells && cells.length > index && cells[index] ? cells[index].value : "—"
    }
    function statusBadge(kind) {
        if (kind === "done") return qsTr("通过")
        if (kind === "bad") return qsTr("不通过")
        if (kind === "wait") return qsTr("提示")
        return qsTr("待核对")
    }
    function statusGlyph(kind) {
        if (kind === "done") return "✓"
        if (kind === "bad") return "!"
        if (kind === "wait") return "·"
        return "·"
    }
    // 5 条检查项：全部来自 PackController 的真实投影，状态由真实计数/门禁用布尔决定
    function checkItems() {
        const p = page.pack
        const known = p.auditProgress >= 0
        const aligned = page.auditAligned
        const list = []
        list.push({
            title: qsTr("导出根遍历"),
            detail: p.auditStateText !== "" ? p.auditStateText : qsTr("尚未核对成品"),
            badge: !known ? qsTr("待核对") : aligned ? page.tr("training.check.ok") : qsTr("不通过"),
            kind: !known ? "neutral" : aligned ? "done" : "bad"
        })
        list.push({
            title: qsTr("成品文件清单"),
            detail: p.auditIssueText !== "" ? p.auditIssueText
                                            : (known ? qsTr("未发现问题") : qsTr("尚未核对成品")),
            badge: p.auditIssueText !== "" ? qsTr("不通过") : known ? page.tr("training.check.ok") : qsTr("待核对"),
            kind: p.auditIssueText !== "" ? "bad" : known ? "done" : "neutral"
        })
        if (p.airProject) {
            const note = p.distributionNoteText
            const satisfied = note === page.tr("pack.dist.satisfied")
            const kind = satisfied ? "done" : (p.distributionApplicable ? "wait" : "wait")
            list.push({
                title: p.distributionTitleText !== "" ? p.distributionTitleText : qsTr("空战成品分配"),
                detail: note !== "" ? note : qsTr("先核对，再预览来源、目标与覆盖清单。"),
                badge: page.statusBadge(kind),
                kind: kind
            })
        } else {
            const kind = p.landAssetWarningText !== "" ? "wait"
                       : p.landAssetBuildText !== "" ? "done" : "neutral"
            list.push({
                title: qsTr("陆战素材与备份"),
                detail: p.landAssetWarningText !== "" ? p.landAssetWarningText
                        : p.landAssetBuildText !== "" ? p.landAssetBuildText
                        : qsTr("构建时先备份并替换对应素材，不改动无关素材"),
                badge: page.statusBadge(kind),
                kind: kind
            })
        }
        const projectOk = p.canDebug
        list.push({
            title: p.fmodTitleText !== "" ? p.fmodTitleText : qsTr("FMOD 工程"),
            detail: p.fmodProjectValue,
            badge: projectOk ? page.tr("training.check.ok") : qsTr("提示"),
            kind: projectOk ? "done" : "wait"
        })
        const stats = p.assetsStats
        let required = NaN
        let matched = NaN
        let mismatch = NaN
        if (stats && stats.length >= 3) {
            required = Number(stats[0].value)
            matched = Number(stats[1].value)
            mismatch = Number(stats[2].value)
        }
        const mappingKind = isNaN(required) ? "neutral"
                          : mismatch > 0 ? "wait"
                          : matched >= required ? "done" : "wait"
        list.push({
            title: qsTr("FMOD 素材映射"),
            detail: !isNaN(required)
                ? qsTr("素材 %1 · 已一致 %2 · 需替换 %3").arg(stats[0].value).arg(stats[1].value).arg(stats[2].value)
                : qsTr("尚未读取素材映射"),
            badge: page.statusBadge(mappingKind),
            kind: mappingKind
        })
        return list
    }


    component Note: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
        wrapMode: Text.Wrap
        lineHeight: 1.32
    }

    component MetaNote: Note {}

    component CardTitle: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.text
        font.pixelSize: Shell.theme.fontSubtitle
        font.weight: Font.DemiBold
        wrapMode: Text.Wrap
    }
    component Kv: FxKvRow {
        labelWidth: 88
        monoValue: false
    }
    // .badge2：20px / 10 圆角 / 10px 半粗 / 5px 圆点

    component Pill: Rectangle {
        id: pill
        property string text: ""
        property string kind: "neutral"   // done | bad | wait | on | neutral
        readonly property color toneColor: pill.kind === "done" ? Shell.theme.success
                                         : pill.kind === "bad" ? Shell.theme.danger
                                         : pill.kind === "wait" ? Shell.theme.warning
                                         : pill.kind === "on" ? Shell.theme.accentText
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
             : pill.kind === "on"
                   ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.accent.r,
                                                          Shell.theme.accent.g,
                                                          Shell.theme.accent.b, 0.10))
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
                    : pill.kind === "on"
                          ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.accent.r,
                                                                 Shell.theme.accent.g,
                                                                 Shell.theme.accent.b, 0.32))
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
    // .card + .card-h：40px 卡头 + 1px 线 + 可配置内边距

    component Card: Rectangle {
        id: card
        property string title: ""
        property string meta: ""
        // 11px 卡头文字链（旧功能收纳位）：动作只放这里，不放大按钮
        property string headerLink: ""
        signal headerLinkTriggered()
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
                    id: cardLink
                    visible: card.headerLink !== ""
                    anchors.right: parent.right
                    anchors.rightMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                    text: card.headerLink
                    textFormat: Text.PlainText
                    color: cardLinkHover.hovered ? Shell.theme.accent : Shell.theme.accentText
                    font.pixelSize: 11
                    font.weight: Font.DemiBold
                    HoverHandler { id: cardLinkHover }
                    MouseArea {
                        anchors.fill: parent
                        anchors.margins: -4
                        cursorShape: Qt.PointingHandCursor
                        onClicked: card.headerLinkTriggered()
                    }
                }
                Text {
                    anchors.right: cardLink.visible ? cardLink.left : parent.right
                    anchors.rightMargin: cardLink.visible ? 10 : 14
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, Math.max(0, card.width * 0.45))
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
    // 11px 文字链（旧动作收纳位）：hover 加深、禁用变灰；不占版式、不做大按钮

    component TextLink: Text {
        id: textLink
        property bool enabledLink: true
        signal activated()
        textFormat: Text.PlainText
        color: !textLink.enabledLink ? Shell.theme.textDisabled
             : textLinkHover.hovered ? Shell.theme.accent : Shell.theme.accentText
        font.pixelSize: 11
        font.weight: Font.DemiBold
        HoverHandler { id: textLinkHover }
        MouseArea {
            anchors.fill: parent
            anchors.margins: -4
            enabled: textLink.enabledLink
            cursorShape: Qt.PointingHandCursor
            onClicked: textLink.activated()
        }
    }
    // .citem：52px 行卡片 = 20px 圆形三态图标 + 标题/说明 + 右侧胶囊

    component BarButton: Rectangle {
        id: barButton
        property string label: ""
        property bool headerStyle: false
        signal activated()
        implicitHeight: barButton.headerStyle ? 30 : 32
        implicitWidth: barButtonRow.implicitWidth + (barButton.headerStyle ? 22 : 24)
        radius: Shell.theme.radiusMd
        color: barHover.hovered && barButton.enabled ? Shell.theme.tint : Shell.theme.surface
        border.width: 1
        border.color: barButton.enabled ? Shell.theme.borderStrong : Shell.theme.border
        opacity: barButton.enabled ? 1 : 0.55
        activeFocusOnTab: true
        HoverHandler { id: barHover }
        Text {
            id: barButtonRow
            anchors.centerIn: parent
            text: barButton.label
            textFormat: Text.PlainText
            color: Shell.theme.text
            font.pixelSize: barButton.headerStyle ? 11 : Shell.theme.fontCaption
            font.weight: Font.DemiBold
        }
        MouseArea {
            anchors.fill: parent
            enabled: barButton.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: barButton.activated()
        }
    }
    // 目标卡（radius 12 / padding 11 13 / mono 名 + 胶囊 + 2 行键值）

    component BankCard: Rectangle {
        id: bank
        property string title: ""
        property string badge: ""
        property string kind: "neutral"
        property var rows: []
        Layout.fillWidth: true
        Layout.preferredHeight: 96
        Layout.fillHeight: true
        radius: Shell.theme.radiusLg
        color: Shell.theme.surface
        border.width: 1
        border.color: bank.kind === "bad" ? Shell.theme.failureBorder : Shell.theme.border
        ColumnLayout {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: 14
            anchors.rightMargin: 14
            anchors.topMargin: 11
            spacing: 6
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Text {
                    Layout.fillWidth: true
                    text: bank.title
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontCaption
                    font.weight: Font.DemiBold
                    elide: Text.ElideMiddle
                    ToolTip.visible: titleHover.hovered && truncated
                    ToolTip.text: text
                    HoverHandler { id: titleHover }
                }
                Pill { text: bank.badge; kind: bank.kind }
            }
            Repeater {
                model: bank.rows
                delegate: RowLayout {
                    required property var modelData
                    Layout.fillWidth: true
                    spacing: 10
                    Text {
                        Layout.preferredWidth: 88
                        text: modelData.label
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                    Text {
                        Layout.fillWidth: true
                        text: modelData.value
                        textFormat: Text.PlainText
                        color: bank.kind === "bad" ? Shell.theme.danger : Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        elide: Text.ElideMiddle
                        ToolTip.visible: pathHover.hovered && truncated
                        ToolTip.text: text
                        HoverHandler { id: pathHover }
                    }
                }
            }
        }
    }
    // .steps：32px 两阶段步骤条（01 校验 · 产物审计 / 02 构建 · bank）

    FileDialog {
        id: fmodFile
        title: page.pack.chooseButtonText
        nameFilters: [page.pack.fsproFilter]
        onAccepted: page.pack.chooseProject(selectedFile)
    }

    ScrollView {
        id: scroll
        anchors.fill: parent
        clip: true
        contentWidth: availableWidth
        contentHeight: body.implicitHeight + 22 + 16
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }

        ColumnLayout {
            id: body
            x: 28
            y: 22
            width: Math.max(0, scroll.availableWidth - 56)
            spacing: 0

            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 46
                RowLayout {
                    anchors.fill: parent
                    anchors.bottomMargin: 12
                    spacing: 10
                    Item {
                        id: packBack
                        objectName: "packagingBackToWorkflow"
                        Layout.preferredWidth: packBackText.implicitWidth
                        Layout.preferredHeight: 24
                        Text {
                            id: packBackText
                            anchors.centerIn: parent
                            text: "← " + (Shell.client.patchProject ? qsTr("语音包更新")
                                : page.toolProject ? qsTr("语音工作台") : qsTr("工作流"))
                            textFormat: Text.PlainText
                            color: backHover.hovered ? Shell.theme.accentText : Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                            font.weight: Font.DemiBold
                        }
                        HoverHandler { id: backHover }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: page.toolProject ? Shell.setPage(5) : Shell.showProjectOverview()
                        }
                    }
                    Rectangle {
                        Layout.preferredWidth: 1
                        Layout.preferredHeight: 13
                        color: Shell.theme.border
                        Layout.alignment: Qt.AlignVCenter
                    }
                    Text {
                        // 稿的左侧组 = 返回 · 分隔 · 标题 · 状态 pill（标题右 10px）；右侧动作组靠弹性空白推到最右
                        Layout.maximumWidth: Math.min(implicitWidth, Math.max(0, parent.width * 0.55))
                        text: page.stageTitle
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: 15
                        font.weight: Font.Bold
                        elide: Text.ElideRight
                    }
                    Pill {
                        kind: page.buildBadgeKind
                        text: page.buildBadgeText
                    }
                    Item { Layout.fillWidth: true }
                    BarButton {
                        objectName: "packAuditReload"
                        headerStyle: true
                        label: page.tr("pack.audit.reload")
                        enabled: page.pack.hasProject && !page.pack.busy
                        onActivated: page.pack.refresh()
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

            Item { Layout.preferredHeight: 14 }

            // ：无阶段条，直接「目标卡 ×2 + 构建日志」
            Item {
                id: stageHost
                Layout.fillWidth: true
                Layout.preferredHeight: Math.max(560, scroll.availableHeight - 96)

ColumnLayout {
                    anchors.fill: parent
                    spacing: 12

                    // 两个目标卡
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 96
                        spacing: 12
                        BankCard {
                            title: page.pack.buildTargetValue !== "" ? page.pack.buildTargetValue
                                                                    : qsTr("构建目标 · bank")
                            badge: page.pack.buildSucceeded ? qsTr("已更新") : qsTr("未产出")
                            kind: page.pack.buildSucceeded ? "done" : "neutral"
                            rows: [
                                { label: page.tr("pack.kv.project"), value: page.pack.fmodProjectValue },
                                { label: page.tr("pack.fmod.platform"), value: page.platformText }
                            ]
                        }
                        BankCard {
                            title: qsTr("本次产物")
                            badge: page.bankCandidates.length > 0
                                   ? qsTr("%1 个").arg(page.bankCandidates.length) : qsTr("无本次产物")
                            kind: page.bankCandidates.length > 0 ? "done" : "neutral"
                            rows: page.bankCandidates.length > 0
                                  ? page.bankCandidates.slice(0, 2).map(function (item, index) {
                                        return { label: qsTr("产物 %1").arg(index + 1),
                                                 value: item.relative_path ? item.relative_path : item.path }
                                    })
                                  : [{ label: qsTr("状态"), value: qsTr("等待构建") }]
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        spacing: 16

                        // 构建日志
                        Card {
                            id: logCard
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            bodyFill: true
                            bodyPadH: 0
                            bodyPadTop: 0
                            bodyPadBottom: 0
                            bodyGap: 0
                            title: qsTr("校对与构建日志")
                            // 稿的卡头是短句（exit 0 · 但判为 unverified）；阻断整句只留在右栏「下一步」
                            meta: page.pack.building
                                  ? (page.pack.jobText !== "" ? page.pack.jobText : "")
                                  : page.pack.buildSucceeded ? page.tr("pack.redesign.success") : ""
                            Rectangle {
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                color: Shell.theme.surfaceAlt
                                Flickable {
                                    id: logFlick
                                    anchors.fill: parent
                                    anchors.margins: 12
                                    clip: true
                                    flickableDirection: Flickable.VerticalFlick
                                    boundsBehavior: Flickable.StopAtBounds
                                    contentWidth: width
                                    contentHeight: Math.max(height, logText.implicitHeight)
                                    ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                                    Text {
                                        id: logText
                                        width: Math.max(0, logFlick.width - 12)
                                        objectName: "packBuildLog"
                                        text: page.pack.logText !== "" ? page.pack.logText : page.pack.logEmptyText
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: Shell.theme.fontCaption
                                        lineHeight: 1.4
                                        wrapMode: Text.Wrap
                                    }
                                }
                            }
                        }

                        ColumnLayout {
                            Layout.preferredWidth: page.sideWidth
                            Layout.minimumWidth: page.sideWidth
                            Layout.maximumWidth: page.sideWidth
                            Layout.fillHeight: true
                            spacing: 12
                            ScrollView {
                                id: buildSideScroll
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                contentWidth: availableWidth
                                contentHeight: buildOptions.implicitHeight
                                clip: true
                                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                                ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                                ColumnLayout {
                                    id: buildOptions
                                    width: buildSideScroll.availableWidth
                                    spacing: 12
                                    Card {
                                        title: qsTr("参数")
                                        meta: qsTr("来自打包设置")
                                        Kv {
                                            visible: page.pack.fmodVersionValue !== ""
                                            label: page.tr("pack.kv.version")
                                            value: page.pack.fmodVersionValue
                                        }
                                        Kv { label: page.tr("pack.kv.project"); value: page.pack.fmodProjectValue }
                                        Kv { label: page.tr("pack.fmod.platform"); value: page.platformText }
                                        Kv { label: qsTr("输出目录"); value: page.publishedRoot !== "" ? page.publishedRoot : "—" }
                                        Note { text: page.pack.auditBoundaryText }
                                    }
                                    Card {
                                        title: page.tr("flow.next.label")
                                        Kv {
                                            label: qsTr("构建状态")
                                            value: page.pack.building
                                                   ? (page.pack.jobText !== "" ? page.pack.jobText : qsTr("构建中"))
                                                   : page.pack.buildSucceeded ? qsTr("成功")
                                                   : page.pack.canBuild ? qsTr("待构建") : qsTr("未解锁")
                                            monoValue: false
                                        }
                                        Note {
                                            objectName: "packBuildReadiness"
                                            visible: text !== ""
                                            text: page.pack.blockerText
                                            color: Shell.theme.warning
                                        }
                                        Note {
                                            text: !page.pack.airProject && page.pack.fmodMessageText !== ""
                                                  ? page.pack.fmodMessageText : page.pack.buildHintText
                                        }
                                        RowLayout {
                                            Layout.fillWidth: true
                                            visible: page.pack.airProject || page.pack.canSync
                                            spacing: 12
                                            TextLink {
                                                objectName: "packSyncAssets"
                                                text: page.pack.syncButtonText
                                                enabledLink: page.pack.canSync
                                                onActivated: page.pack.syncPreview()
                                            }
                                            TextLink {
                                                objectName: "packExternalProducts"
                                                visible: page.pack.externalAvailable
                                                text: page.tr("pack.page.external_button")
                                                enabledLink: page.pack.canPreviewExternal
                                                onActivated: page.pack.externalPreview()
                                            }
                                        }
                                        Kv {
                                            visible: page.pack.bankDirectory !== ""
                                            label: qsTr("已回存 Bank")
                                            value: page.pack.bankDirectory
                                        }
                                        FxButton {
                                            objectName: "packOpenBankDirectory"
                                            visible: page.pack.bankDirectory !== ""
                                            label: qsTr("打开 Bank 目录")
                                            onActivated: page.directoryError = Shell.openLocalPath(page.pack.bankDirectory) ? "" : Shell.openPathError
                                        }
                                        Note {
                                            objectName: "packActionError"
                                            visible: !page.pack.busy && text !== ""
                                            text: page.pack.errorLabel
                                            color: Shell.theme.failure
                                        }
                                        Note { visible: !page.pack.busy && text !== ""; text: page.pack.errorDetail }
                                    }
                                    // FMOD 配置：稿里不在主流程 → 只保留 40px 卡头 + 11px 文字链
                                    Card {
                                        objectName: "packFmodConfig"
                                        title: page.tr("pack.redesign.configuration")
                                        headerLink: page.fmodExpanded ? qsTr("收起") : qsTr("展开")
                                        onHeaderLinkTriggered: page.fmodExpanded = !page.fmodExpanded
                                        bodyPadTop: 0
                                        bodyPadBottom: 0
                                        ColumnLayout {
                                            visible: page.fmodExpanded
                                            Layout.fillWidth: true
                                            Layout.topMargin: 12
                                            Layout.bottomMargin: 12
                                            spacing: 10
                                            MetaNote { visible: text !== ""; text: page.pack.debugHintText }
                                            Kv { label: page.tr("pack.kv.fmod_exe"); value: page.pack.fmodExecutableValue }
                                            Kv { label: page.tr("pack.kv.project"); value: page.pack.fmodProjectValue }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 8
                                                BarButton {
                                                    label: page.pack.chooseButtonText
                                                    enabled: page.pack.canChooseProject
                                                    onActivated: fmodFile.open()
                                                }
                                                Item { Layout.fillWidth: true }
                                                FxSegmented {
                                                    visible: page.pack.platformOptions.length <= 1
                                                    labels: page.pack.platformOptions
                                                    currentIndex: page.pack.platformIndex
                                                    segWidth: Math.max(96, Math.min(190, page.sideWidth * 0.42))
                                                    interactive: false
                                                    Layout.alignment: Qt.AlignVCenter
                                                }
                                                FxComboBox {
                                                    visible: page.pack.platformOptions.length > 1
                                                    Layout.preferredWidth: Math.min(200, page.sideWidth * 0.42)
                                                    model: page.pack.platformOptions
                                                    currentIndex: page.pack.platformIndex
                                                    label: currentIndex >= 0 && currentIndex < model.length ? model[currentIndex] : ""
                                                    accessibleName: page.pack.platformLabelText
                                                    enabled: page.pack.canChooseProject && model.length > 1
                                                    onActivated: function (index) { page.pack.selectPlatformAt(index) }
                                                    Layout.alignment: Qt.AlignVCenter
                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 8
                                                FxButton {
                                                    objectName: "packDebugExactProject"
                                                    compact: true
                                                    label: page.pack.debugButtonText
                                                    enabled: page.pack.canDebug
                                                    onActivated: page.pack.debugOpen()
                                                }
                                                FxButton {
                                                    objectName: "packOpenPublishedOutput"
                                                    compact: true
                                                    label: page.tr("pack.redesign.open_published")
                                                    enabled: page.publishedRoot !== ""
                                                    onActivated: {
                                                        page.directoryError = ""
                                                        if (!Shell.openLocalPath(page.publishedRoot))
                                                            page.directoryError = Shell.openPathError
                                                    }
                                                }
                                                Item { Layout.fillWidth: true }
                                            }
                                            MetaNote { visible: text !== ""; text: page.pack.fmodMessageText; color: Shell.theme.warning }
                                            // RWR 播报方式（空战构建参数）
                                            RowLayout {
                                                Layout.fillWidth: true
                                                visible: page.pack.distributionApplicable
                                                spacing: 12
                                                Text {
                                                    text: page.tr("pack.redesign.rwr")
                                                    color: Shell.theme.textSecondary
                                                    font.pixelSize: Shell.theme.fontCaption
                                                    Layout.alignment: Qt.AlignVCenter
                                                }
                                                Item { Layout.fillWidth: true }
                                                FxSegmented {
                                                    objectName: "packRwrMode"
                                                    labels: [page.tr("pack.redesign.rwr_stock"), page.tr("pack.redesign.rwr_no_loop")]
                                                    currentIndex: page.rwrBeepMode === "no_loop" ? 1 : 0
                                                    segWidth: 104
                                                    interactive: !page.pack.busy && page.pack.rwrNoLoopAvailable
                                                    Layout.alignment: Qt.AlignVCenter
                                                    onActivated: function (index) { page.rwrBeepMode = index === 1 ? "no_loop" : "stock" }
                                                }
                                            }
                                            MetaNote {
                                                visible: page.pack.distributionApplicable && !page.pack.rwrNoLoopAvailable
                                                text: page.pack.rwrNoLoopReason
                                            }
                                            // 陆战素材告警 / 构建结果（既有能力）
                                            ColumnLayout {
                                                id: landAssetWarnings
                                                objectName: "packLandAssetWarnings"
                                                Layout.fillWidth: true
                                                visible: page.pack.landAssetWarningText !== ""
                                                property bool expanded: false
                                                RowLayout {
                                                    Layout.fillWidth: true
                                                    spacing: 8
                                                    Note { text: page.pack.landAssetWarningText; color: Shell.theme.warning }
                                                    FxButton {
                                                        compact: true
                                                        label: page.tr(landAssetWarnings.expanded ? "preparation.remedy.hide_details" : "preparation.remedy.details")
                                                        onActivated: landAssetWarnings.expanded = !landAssetWarnings.expanded
                                                    }
                                                }
                                                ListView {
                                                    id: landAssetWarningList
                                                    objectName: "packLandAssetWarningPaths"
                                                    Layout.fillWidth: true
                                                    Layout.preferredHeight: Math.min(140, Math.max(44, count * 30))
                                                    visible: landAssetWarnings.expanded
                                                    clip: true
                                                    spacing: 6
                                                    model: visible ? page.pack.landAssetWarningPaths : []
                                                    boundsBehavior: Flickable.StopAtBounds
                                                    ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                                                    delegate: TextEdit {
                                                        required property string modelData
                                                        width: Math.max(0, landAssetWarningList.width - 12)
                                                        height: contentHeight
                                                        text: "Assets/" + modelData
                                                        readOnly: true
                                                        selectByMouse: true
                                                        textFormat: TextEdit.PlainText
                                                        wrapMode: TextEdit.WrapAnywhere
                                                        color: Shell.theme.textSecondary
                                                        font.pixelSize: 11
                                                    }
                                                }
                                            }
                                            Note { objectName: "packLandAssetBuildResult"; visible: text !== ""; text: page.pack.landAssetBuildText }
                                            BarButton {
                                                objectName: "packLandAssetReport"
                                                visible: page.pack.landAssetReportPath !== ""
                                                label: page.tr("pack.land.open_report")
                                                onActivated: {
                                                    page.directoryError = ""
                                                    if (!Shell.openLocalPath(page.pack.landAssetReportPath))
                                                        page.directoryError = Shell.openPathError
                                                }
                                            }
                                            // FMOD 音轨增益（空战工程）
                                            ColumnLayout {
                                                objectName: "packGroupGains"
                                                Layout.fillWidth: true
                                                visible: page.pack.airProject
                                                spacing: 8
                                                Repeater {
                                                    model: ["vws", "rwr", "kill"]
                                                    delegate: RowLayout {
                                                        id: gainRow
                                                        required property string modelData
                                                        readonly property string title: ({
                                                            vws: "VWS", rwr: "RWR", kill: qsTr("击杀音效")
                                                        })[modelData]
                                                        readonly property bool configured: page.pack.groupGains[modelData] !== undefined
                                                        Layout.fillWidth: true
                                                        enabled: configured && !page.pack.busy && !page.pack.savingGain
                                                                 && (modelData !== "kill" || page.pack.killCount > 0)
                                                        opacity: enabled || page.pack.savingGain ? 1 : 0.55
                                                        Text {
                                                            Layout.preferredWidth: 60
                                                            text: gainRow.title; color: Shell.theme.text
                                                            font.pixelSize: Shell.theme.fontCaption
                                                        }
                                                        Slider {
                                                            id: gainSlider
                                                            objectName: "packGain_" + gainRow.modelData
                                                            Layout.fillWidth: true
                                                            from: -10; to: 10; stepSize: 0.1
                                                            snapMode: Slider.SnapAlways; wheelEnabled: false
                                                            palette.highlight: Shell.theme.accent
                                                            palette.dark: Shell.theme.accent
                                                            Accessible.name: gainRow.title
                                                            readonly property string scope: JSON.stringify([Shell.client.openedPath, gainRow.modelData])
                                                            property string dragScope: ""
                                                            property real chosenValue: 0
                                                            Binding on value {
                                                                when: !gainSlider.pressed && !page.pack.savingGain
                                                                value: page.pack.groupGains[gainRow.modelData] || 0
                                                                restoreMode: Binding.RestoreNone
                                                            }
                                                            onPressedChanged: {
                                                                if (pressed) { dragScope = scope; chosenValue = value }
                                                                else if (dragScope !== "") {
                                                                    if (dragScope === scope) page.pack.saveGroupGain(gainRow.modelData, chosenValue)
                                                                    dragScope = ""
                                                                }
                                                            }
                                                            onMoved: {
                                                                chosenValue = Math.round(value * 10) / 10
                                                                if (!pressed) page.pack.saveGroupGain(gainRow.modelData, chosenValue)
                                                            }
                                                        }
                                                        Text {
                                                            Layout.preferredWidth: 58
                                                            horizontalAlignment: Text.AlignRight
                                                            text: gainRow.configured ? (gainSlider.value > 0 ? "+" : "")
                                                                + gainSlider.value.toFixed(1) + " dB" : "—"
                                                            color: Shell.theme.textSecondary
                                                            font.pixelSize: Shell.theme.fontCaption
                                                        }
                                                    }
                                                }
                                            }
                                            Note { visible: text !== ""; text: page.directoryError; color: Shell.theme.failure }
                                        }
                                    }
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                visible: page.pack.airProject && page.pack.distributionApplicable
                                spacing: 8
                                BarButton {
                                    objectName: "packDistributionPreview"
                                    Layout.fillWidth: true
                                    label: qsTr("预览空战分配")
                                    enabled: page.pack.canPreviewDistribution
                                    onActivated: page.pack.distributionPreview()
                                }
                                BarButton {
                                    visible: !page.pack.canPreviewDistribution && !page.pack.busy
                                    label: page.pack.auditButtonText
                                    enabled: page.pack.canAudit
                                    onActivated: page.pack.runAudit()
                                }
                            }
                            Note {
                                Layout.fillWidth: true
                                visible: page.pack.airProject && page.pack.distributionApplicable
                                         && !page.pack.canPreviewDistribution && !page.pack.busy
                                text: page.pack.auditStatus === "failed" ? page.pack.auditLeadText
                                    : page.pack.auditIssueText || page.pack.auditStateText || qsTr("请先核对当前成品。")
                            }
                            RowLayout {
                                id: buildButtons
                                Layout.fillWidth: true
                                spacing: 8
                                BarButton {
                                    objectName: "packOpenBuildDirectory"
                                    Layout.fillWidth: true
                                    Layout.preferredWidth: 1
                                    label: qsTr("打开构建目录")
                                    enabled: page.publishedRoot !== ""
                                    onActivated: {
                                        page.directoryError = ""
                                        if (!Shell.openLocalPath(page.publishedRoot))
                                            page.directoryError = Shell.openPathError
                                    }
                                }
                                PrimaryButton {
                                    objectName: "packBuildBank"
                                    Layout.fillWidth: true
                                    Layout.preferredWidth: 1
                                    Layout.preferredHeight: 32
                                    label: page.pack.buildButtonText
                                    enabled: page.pack.building || (page.pack.canBuild && !page.pack.busy
                                        && (!page.pack.distributionApplicable || page.rwrBeepMode !== "no_loop"
                                            || page.pack.rwrNoLoopAvailable))
                                    onActivated: page.pack.buildOrCancel(page.pack.distributionApplicable ? page.rwrBeepMode : "stock")
                                }
                            }
                            FxButton {
                                objectName: "packOpenAuthor"
                                Layout.fillWidth: true
                                Layout.preferredHeight: 2 * buildButtons.implicitHeight
                                label: qsTr("aimerwt适配")
                                enabled: page.pack.hasProject && !Shell.author.busy
                                onActivated: Shell.author.requestOpen()
                            }
                        }
                    }
                }
            }
        }
    }

    PackagingConfirmPopup { visible: page.visible && page.pack.confirmVisible }
}
