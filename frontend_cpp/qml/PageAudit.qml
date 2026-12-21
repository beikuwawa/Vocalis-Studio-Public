// 由 PagePackaging.qml 拆分

import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: page
    readonly property var pack: Shell.pack
    readonly property bool toolProject: Shell.client.openedWorkflow === "tools" && !Shell.client.patchProject
    readonly property int sideWidth: Math.max(340, Math.min(480, Math.round(body.width * 0.34)))
    property string directoryError: ""
    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    // 数据投影（只读）
    readonly property bool auditKnown: pack.auditStatus === "passed" || pack.auditStatus === "issues"
    readonly property bool auditAligned: pack.auditStatus === "passed"
    readonly property bool auditHasIssues: pack.auditIssueText !== ""
    readonly property var auditCells: pack.auditStats
    readonly property var bankCandidates: pack.completedBankCandidates ? pack.completedBankCandidates : []
    readonly property string publishedRoot: pack.publishedOutputPath
    readonly property string stageTitle: page.tr("project.workspace.canvas.station.audit")
    readonly property string auditBadgeText: pack.auditBadgeText
    readonly property string auditBadgeKind: page.auditAligned ? "done"
                                            : page.auditHasIssues ? "bad"
                                            : pack.busy ? "on" : "neutral"
    readonly property string buildBadgeText: pack.building ? (pack.jobText !== "" ? pack.jobText : page.tr("pack.job.running"))
                                            : pack.buildSucceeded ? page.tr("pack.redesign.success")
                                            : pack.errorLabel !== "" ? pack.errorLabel : qsTr("未解锁")
    readonly property string buildBadgeKind: pack.buildSucceeded ? "done"
                                            : (pack.errorLabel !== "" || page.auditHasIssues) ? "bad"
                                            : pack.building ? "on" : "wait"
    readonly property string platformText: pack.platformOptions.length > pack.platformIndex
        ? pack.platformOptions[pack.platformIndex] : "—"

    Rectangle { anchors.fill: parent; color: Shell.theme.bg; z: -1 }

    function cellValue(cells, index) {
        return cells && cells.length > index && cells[index] ? cells[index].value : "—"
    }
    // 页面拆分后：07 → 08 的跳转（Shell.page 11 = PageBuild；Root 页面栈已接线）
    function requestBuildPage() { Shell.setPage(11) }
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
        const known = page.auditKnown
        const aligned = page.auditAligned
        const list = []
        list.push({
            title: qsTr("导出根遍历"),
            detail: p.auditStatus === "failed" ? p.auditLeadText : p.auditStateText !== "" ? p.auditStateText : qsTr("尚未核对成品"),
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

    component CheckRow: Item {
        id: check
        property string kind: "neutral"
        property string glyph: "·"
        property string title: ""
        property string detail: ""
        property string badge: ""
        readonly property color toneColor: check.kind === "done" ? Shell.theme.success
                                         : check.kind === "bad" ? Shell.theme.danger
                                         : check.kind === "wait" ? Shell.theme.warning
                                         : Shell.theme.textDisabled
        Layout.fillWidth: true
        Layout.preferredHeight: Math.max(52, checkDescription.implicitHeight + 12)
        Rectangle {
            id: checkIcon
            x: 14
            anchors.verticalCenter: parent.verticalCenter
            width: 20; height: 20; radius: 10
            color: check.kind === "done"
                       ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.success.r,
                                                              Shell.theme.success.g,
                                                              Shell.theme.success.b, 0.09))
                 : check.kind === "bad" ? Shell.theme.failureTint
                 : check.kind === "wait"
                       ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.warning.r,
                                                              Shell.theme.warning.g,
                                                              Shell.theme.warning.b, 0.10))
                 : Shell.theme.surfaceAlt
            border.width: 1
            border.color: check.kind === "done"
                              ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.success.r,
                                                                     Shell.theme.success.g,
                                                                     Shell.theme.success.b, 0.28))
                        : check.kind === "bad" ? Shell.theme.failureBorder
                        : check.kind === "wait"
                              ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.warning.r,
                                                                     Shell.theme.warning.g,
                                                                     Shell.theme.warning.b, 0.26))
                        : Shell.theme.border
            Text {
                anchors.centerIn: parent
                text: check.glyph
                textFormat: Text.PlainText
                color: check.toneColor
                font.pixelSize: 11
                font.weight: Font.Bold
            }
        }
        ColumnLayout {
            id: checkDescription
            anchors.left: checkIcon.right
            anchors.leftMargin: 11
            anchors.right: checkPill.left
            anchors.rightMargin: 12
            anchors.verticalCenter: parent.verticalCenter
            spacing: 2
            Text {
                Layout.fillWidth: true
                text: check.title
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                font.weight: Font.DemiBold
                elide: Text.ElideRight
            }
            Text {
                Layout.fillWidth: true
                text: check.detail
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.Wrap
            }
        }
        Pill {
            id: checkPill
            anchors.right: parent.right
            anchors.rightMargin: 14
            anchors.verticalCenter: parent.verticalCenter
            text: check.badge
            kind: check.kind
        }
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 1
            color: Shell.theme.border
        }
    }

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
                        kind: page.auditBadgeKind
                        text: page.auditHasIssues
                              ? qsTr("失败 · %1 项不通过").arg(page.cellValue(page.auditCells, 2))
                              : page.auditBadgeText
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

            // ：无阶段条，直接「检查项 + 不通过明细」两栏
            Item {
                id: stageHost
                Layout.fillWidth: true
                Layout.preferredHeight: Math.max(560, scroll.availableHeight - 96, auditRow.implicitHeight)

                GridLayout {
                    id: auditRow
                    anchors.fill: parent
                    columns: width < 884 ? 1 : 2
                    columnSpacing: 16
                    rowSpacing: 16

                    // 左：检查项 + 不通过明细
                    Card {
                        id: auditCard
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        bodyFill: true
                        bodyPadH: 0
                        bodyPadTop: 8
                        bodyPadBottom: 8
                        bodyGap: 0
                        title: qsTr("检查项")
                        meta: page.publishedRoot !== "" ? page.publishedRoot : ""
                        Repeater {
                            model: page.checkItems()
                            delegate: CheckRow {
                                required property var modelData
                                kind: modelData.kind
                                glyph: page.statusGlyph(modelData.kind)
                                title: modelData.title
                                detail: modelData.detail
                                badge: modelData.badge
                            }
                        }
                        // .failhead + 明细控制（筛选 / 翻页 / 打开所在目录）合并成一行
                        Item {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 34
                            visible: page.auditHasIssues
                            Rectangle {
                                anchors.top: parent.top
                                anchors.left: parent.left
                                anchors.right: parent.right
                                height: 1
                                color: Shell.theme.border
                            }
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 14
                                anchors.rightMargin: 14
                                spacing: 8
                                Text {
                                    text: qsTr("不通过明细")
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textDisabled
                                    font.pixelSize: 10
                                    font.weight: Font.Bold
                                    font.letterSpacing: 1
                                    Layout.alignment: Qt.AlignVCenter
                                }
                                Item { Layout.fillWidth: true }
                                FxComboBox {
                                    Layout.preferredWidth: 132
                                    model: [page.tr("pack.page.issues_only"), page.tr("pack.page.show_all")]
                                    currentIndex: page.pack.auditModeIndex
                                    label: currentIndex >= 0 && currentIndex < model.length ? model[currentIndex] : ""
                                    accessibleName: page.tr("pack.page.result_filter")
                                    onActivated: function (index) { page.pack.setAuditMode(index) }
                                }
                                FxComboBox {
                                    Layout.preferredWidth: 140
                                    visible: !page.pack.airProject && auditCard.width > 900
                                    model: page.pack.auditSectionOptions
                                    currentIndex: page.pack.auditSectionIndex
                                    label: currentIndex >= 0 && currentIndex < model.length ? model[currentIndex] : ""
                                    accessibleName: page.tr("pack.page.all_sections")
                                    onActivated: function (index) { page.pack.setAuditSection(index) }
                                }
                                FxComboBox {
                                    Layout.preferredWidth: 140
                                    visible: !page.pack.airProject && auditCard.width > 900
                                    model: page.pack.auditCategoryOptions
                                    currentIndex: page.pack.auditCategoryIndex
                                    label: currentIndex >= 0 && currentIndex < model.length ? model[currentIndex] : ""
                                    accessibleName: page.tr("pack.page.all_categories")
                                    onActivated: function (index) { page.pack.setAuditCategory(index) }
                                }
                                MetaNote {
                                    Layout.fillWidth: false
                                    text: page.pack.issuePageText
                                }
                                FxButton { compact: true; label: "‹"; enabled: page.pack.issueCanPrev; onActivated: page.pack.previousIssues(); Accessible.name: page.tr("land.page.prev") }
                                FxButton { compact: true; label: "›"; enabled: page.pack.issueCanNext; onActivated: page.pack.nextIssues(); Accessible.name: page.tr("land.page.next") }
                                FxButton {
                                    objectName: "packagingOpenIssueFolder"
                                    compact: true
                                    label: page.tr("pack.page.open_directory")
                                    enabled: page.pack.canOpenSelectedIssue
                                    onActivated: {
                                        page.directoryError = ""
                                        if (!Shell.openLocalPath(page.pack.selectedIssueDirectory()))
                                            page.directoryError = Shell.openPathError
                                    }
                                }
                            }
                        }
                        // 明细表：.frow = mono 文件名+ 红字原因；对象名是 packagingcontext 的断言锚点
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 210
                            Layout.minimumHeight: 210
                            Layout.leftMargin: 14
                            Layout.rightMargin: 14
                            color: Shell.theme.surface
                            ListView {
                                id: auditList
                                objectName: "packagingAuditTable"
                                anchors.fill: parent
                                clip: true
                                focus: true
                                activeFocusOnTab: true
                                enabled: !page.pack.issueRowsBusy
                                model: page.pack.issues
                                boundsBehavior: Flickable.StopAtBounds
                                ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                                Keys.onPressed: function (event) {
                                    if (event.key === Qt.Key_Down && page.pack.issues.count > 0) {
                                        const row = Math.min(page.pack.issues.count - 1, page.pack.selectedIssue + 1)
                                        page.pack.selectIssue(row); auditList.positionViewAtIndex(row, ListView.Contain); event.accepted = true
                                    } else if (event.key === Qt.Key_Up && page.pack.issues.count > 0) {
                                        const row = Math.max(0, page.pack.selectedIssue - 1)
                                        page.pack.selectIssue(row); auditList.positionViewAtIndex(row, ListView.Contain); event.accepted = true
                                    }
                                }
                                delegate: Rectangle {
                                    id: failRow
                                    required property int index
                                    required property string trigger
                                    required property string filename
                                    required property string statusText
                                    required property string messageText
                                    width: auditList.width
                                    // 30px = 210/7：明细区固定 7 行整行显示，不出现半行（稿 .frow 无滚动截断）
                                    height: 30
                                    // .frow 无行分隔线、无表格选中底色；选中态只留设计系统 .row.on 的左侧 2px 强调条
                                    color: failHover.hovered ? Shell.theme.hover : "transparent"
                                    Accessible.role: Accessible.ListItem
                                    Accessible.name: trigger
                                    Rectangle {
                                        width: 2
                                        height: 16
                                        radius: 1
                                        anchors.left: parent.left
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: Shell.theme.accent
                                        visible: failRow.index === page.pack.selectedIssue
                                    }
                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 14
                                        anchors.rightMargin: 14
                                        spacing: 12
                                        Text {
                                            Layout.preferredWidth: 250
                                            text: failRow.trigger !== "" ? failRow.trigger : failRow.filename
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: 11
                                            font.family: "Consolas"
                                            elide: Text.ElideMiddle
                                            Layout.alignment: Qt.AlignVCenter
                                        }
                                        Text {
                                            Layout.fillWidth: true
                                            text: failRow.messageText !== ""
                                                  ? failRow.statusText + "：" + failRow.messageText
                                                  : failRow.statusText
                                            textFormat: Text.PlainText
                                            color: Shell.theme.danger
                                            font.pixelSize: 10
                                            elide: Text.ElideRight
                                            Layout.alignment: Qt.AlignVCenter
                                        }
                                    }
                                    HoverHandler { id: failHover }
                                    ToolTip.visible: failHover.hovered
                                    ToolTip.text: failRow.trigger + "\n" + failRow.messageText
                                    MouseArea {
                                        anchors.fill: parent
                                        onClicked: {
                                            auditList.forceActiveFocus()
                                            page.pack.selectIssue(failRow.index)
                                        }
                                    }
                                }
                                Note {
                                    anchors.centerIn: parent
                                    width: parent.width - 24
                                    visible: page.pack.issues.empty
                                    text: page.pack.auditStateText
                                    horizontalAlignment: Text.AlignHCenter
                                }
                            }
                        }
                        Note { visible: page.pack.issueRowsError !== ""; text: page.pack.issueRowsError; color: Shell.theme.failure }
                        FxButton {
                            visible: page.pack.issueRowsError !== ""
                            label: page.tr("settings.retry")
                            enabled: !page.pack.issueRowsBusy
                            onActivated: page.pack.reloadIssueRows()
                        }
                        Note { visible: text !== ""; text: page.directoryError; color: Shell.theme.failure }
                        // 吸收卡片剩余高度：Qt 6.7 的 ColumnLayout 在无 fillHeight
                        Item { Layout.fillWidth: true; Layout.fillHeight: true }
                    }

                    ColumnLayout {
                        id: auditSide
                        Layout.preferredWidth: page.sideWidth
                        Layout.minimumWidth: page.sideWidth
                        Layout.maximumWidth: auditRow.columns === 1 ? auditRow.width : page.sideWidth
                        Layout.fillWidth: auditRow.columns === 1
                        Layout.fillHeight: true
                        spacing: 12
                        Card {
                            title: qsTr("参数")
                            // 旧入口收纳：FMOD 配置不在右栏，用 11px 卡头文字链通往构建阶段的折叠卡
                            headerLink: qsTr("FMOD 配置")
                            onHeaderLinkTriggered: page.requestBuildPage()
                            Kv { label: qsTr("导出根"); value: page.publishedRoot !== "" ? page.publishedRoot : "—" }
                            Kv { label: qsTr("本次条目"); value: page.cellValue(page.auditCells, 0) }
                            Kv { label: qsTr("已就绪"); value: page.cellValue(page.auditCells, 1) }
                            Kv { label: qsTr("问题"); value: page.cellValue(page.auditCells, 2) }
                            Kv { label: qsTr("核对状态"); value: page.auditBadgeText; monoValue: false }
                            Note { visible: page.pack.auditStatus === "failed"; text: page.pack.auditLeadText; color: Shell.theme.danger }
                            Note { text: page.pack.auditBoundaryText }
                        }
                        Card {
                            title: page.pack.airProject ? qsTr("通过后") : qsTr("陆战构建")
                            Kv {
                                label: page.tr("project.workspace.canvas.station.build")
                                value: page.pack.canBuild ? qsTr("已解锁")
                                     : page.pack.blockerText || (page.pack.busy ? page.pack.jobText : qsTr("未解锁"))
                            }
                            Note {
                                text: page.pack.airProject
                                      ? qsTr("空战成品校验通过后，可在校对打包页预览分配。")
                                      : qsTr("构建时按所选范围核对车组或无线电素材，有缺项时请按提示确认。")
                            }
                            // 07 → 08：独立页面跳转（Shell.page 11 = PageBuild），替代旧的阶段条切换
                            TextLink {
                                objectName: "packOpenBuildPage"
                                text: page.tr("pack.action.open_fmod")
                                enabledLink: page.pack.hasProject
                                onActivated: page.requestBuildPage()
                            }
                        }
                        Item { Layout.fillHeight: true }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            BarButton {
                                objectName: "packagingOpenProductsDirectory"
                                Layout.fillWidth: true
                                label: qsTr("打开产物目录")
                                enabled: page.publishedRoot !== ""
                                onActivated: {
                                    page.directoryError = ""
                                    if (!Shell.openLocalPath(page.publishedRoot))
                                        page.directoryError = Shell.openPathError
                                }
                            }
                            PrimaryButton {
                                objectName: "packAuditRun"
                                Layout.fillWidth: true
                                Layout.preferredHeight: 32
                                label: page.pack.auditButtonText
                                enabled: page.pack.canAudit
                                onActivated: page.pack.runAudit()
                            }
                        }
                    }
                }
            }
        }
    }

}
