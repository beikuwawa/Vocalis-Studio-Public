// 组合与试听：左「GPT / SoVITS 权重 + 组合」/ 中「试听」/ 右「下一步 + 主 CTA」
import QtQuick
import QtQuick.Window
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import Vocalis 1.0

Rectangle {
    id: page
    objectName: "modelAuditionPage"
    color: Shell.theme.bg
    property bool snapshotExpanded: false
    property bool embedded: false
    function t(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    // 数据投影（只读）
    readonly property var modelSelection: Shell.infer.modelSelection
    readonly property var gptRows: modelSelection && modelSelection.gpt ? modelSelection.gpt : []
    readonly property var sovitsRows: modelSelection && modelSelection.sovits ? modelSelection.sovits : []
    readonly property string selectedGptId: modelSelection ? (modelSelection.selected_gpt || "") : ""
    readonly property string selectedSovitsId: modelSelection ? (modelSelection.selected_sovits || "") : ""
    readonly property var externalModel: modelSelection && modelSelection.external ? modelSelection.external : ({})
    readonly property bool externalConfigured: externalModel.configured === true
    readonly property bool modelsSelectable: Shell.infer.hasSession && !Shell.infer.modelSelecting
                                              && !page.externalConfigured
    readonly property var gptChosen: page.rowOf(page.gptRows, page.selectedGptId)
    readonly property var sovitsChosen: page.rowOf(page.sovitsRows, page.selectedSovitsId)
    readonly property bool pairChosen: page.selectedGptId !== "" && page.selectedSovitsId !== ""
    readonly property int playedMs: Shell.infer.player.positionMs
    readonly property int totalMs: Shell.infer.player.durationMs
    readonly property real playedRatio: Shell.infer.hasResult ? Shell.infer.player.positionRatio : 0
    readonly property string referenceLine: Shell.infer.referenceName !== ""
        ? qsTr("参考音：%1 · %2").arg(Shell.infer.referenceName).arg(Shell.infer.referenceDuration)
        : page.t("flow.infer.no_refs")
    readonly property string durationText: page.totalMs > 0 ? page.clock(page.totalMs)
                                        : Shell.infer.hasResult ? Shell.infer.resultDuration : "0:00"
    readonly property string positionText: page.clock(page.playedMs) + " / " + page.durationText
    readonly property string statusLine: Shell.infer.statusLabel !== "" ? Shell.infer.statusLabel
                                                                      : qsTr("待开始")

    function rowOf(rows, id) {
        if (!rows || !id) return ({})
        for (var i = 0; i < rows.length; ++i)
            if (rows[i] && rows[i].id === id) return rows[i]
        return ({})
    }
    function fileNameOf(path) {
        if (!path) return ""
        const parts = String(path).split(/[\\/]/)
        return parts.length > 0 ? parts[parts.length - 1] : String(path)
    }
    function formatCount(value) {
        const text = value === undefined || value === null ? "" : String(value)
        if (!/^\d+$/.test(text)) return text !== "" ? text : "—"
        return text.replace(/\B(?=(\d{3})+(?!\d))/g, ",")
    }
    function clock(ms) {
        const total = Math.max(0, Math.round(Number(ms) / 1000))
        const minute = Math.floor(total / 60)
        const second = total - minute * 60
        return minute + ":" + (second < 10 ? "0" : "") + second
    }
    function clockOf(iso) {
        if (!iso) return ""
        const date = new Date(iso)
        if (isNaN(date.getTime())) return ""
        const hours = date.getHours()
        const minutes = date.getMinutes()
        return (hours < 10 ? "0" : "") + hours + ":" + (minutes < 10 ? "0" : "") + minutes
    }
    function selectWeight(role, id) {
        if (!page.modelsSelectable) return
        const rows = role === "sovits" ? page.sovitsRows : page.gptRows
        for (var i = 0; i < rows.length; ++i) {
            if (rows[i] && rows[i].id === id) {
                Shell.infer.selectModel(role === "sovits" ? "sovits" : "gpt", i)
                return
            }
        }
    }
    function languageLabel(code) {
        if (code === "") return "—"
        const key = "air.language." + code
        const label = page.t(key)
        return label !== key ? label : code
    }

    // 版式小件
    component Caption: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        wrapMode: Text.Wrap
        lineHeight: 1.45
    }
    // .kv：12px 灰标签 + 右值（真实数据）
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
            Layout.maximumWidth: Math.max(0, kv.width * 0.62)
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
    // 11px 文字链（旧功能收纳入口 / 低干扰动作）：hover 加深，禁用变灰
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
    component WeightRow: Rectangle {
        id: wrow
        property string fileName: ""
        property string metaText: ""
        property bool chosen: false
        property bool selectable: true
        property string role: "gpt"
        signal picked(string role, string id)
        readonly property string rowId: wrow.modelId
        property string modelId: ""
        Layout.fillWidth: true
        Layout.preferredHeight: 34
        color: wrow.chosen ? Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                                     Shell.theme.accent.b, 0.12)
                           : wrowHover.hovered ? Shell.theme.hover : "transparent"
        opacity: wrow.selectable ? 1 : 0.6
        Rectangle {
            id: radio
            x: 13
            anchors.verticalCenter: parent.verticalCenter
            width: 14; height: 14; radius: 7
            color: Shell.theme.surface
            border.width: 1
            border.color: wrow.chosen ? Shell.theme.accent : Shell.theme.borderStrong
            Rectangle {
                anchors.centerIn: parent
                width: 8; height: 8; radius: 4
                color: Shell.theme.accent
                visible: wrow.chosen
            }
        }
        Text {
            anchors.left: radio.right
            anchors.leftMargin: 9
            anchors.right: wrowMeta.left
            anchors.rightMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            text: wrow.fileName
            textFormat: Text.PlainText
            color: Shell.theme.text
            font.pixelSize: 12
            font.family: "Consolas"
            font.weight: Font.Bold
            elide: Text.ElideMiddle
        }
        Text {
            id: wrowMeta
            anchors.right: parent.right
            anchors.rightMargin: 13
            anchors.verticalCenter: parent.verticalCenter
            text: wrow.metaText
            textFormat: Text.PlainText
            color: Shell.theme.textDisabled
            font.pixelSize: 11
            font.family: "Consolas"
        }
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 1
            color: Shell.theme.border
        }
        HoverHandler { id: wrowHover }
        MouseArea {
            anchors.fill: parent
            enabled: wrow.selectable
            cursorShape: Qt.PointingHandCursor
            onClicked: wrow.picked(wrow.role, wrow.modelId)
        }
    }
    // card + -h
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
    // 友好提示卡：左侧 2px 色条 + tint 底 + 图标位，用于未生成态、权重不可用、播放失败等；不放裸红字
    component HintCard: Rectangle {
        id: hint
        property string text: ""
        property string kind: "warn"   // warn | bad | empty
        readonly property color toneColor: hint.kind === "bad" ? Shell.theme.danger
                                         : hint.kind === "warn" ? Shell.theme.warning
                                         : Shell.theme.textSecondary
        Layout.fillWidth: true
        visible: text !== ""
        implicitHeight: 34
        radius: Shell.theme.radiusMd
        color: hint.kind === "bad" ? Shell.theme.failureTint
             : hint.kind === "warn"
                   ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.warning.r,
                                                          Shell.theme.warning.g,
                                                          Shell.theme.warning.b, 0.08))
             : Shell.theme.surfaceAlt
        border.width: 1
        border.color: hint.kind === "bad" ? Shell.theme.failureBorder
                    : hint.kind === "warn"
                          ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.warning.r,
                                                                 Shell.theme.warning.g,
                                                                 Shell.theme.warning.b, 0.24))
                    : Shell.theme.border
        Rectangle {
            x: 0
            y: 6
            width: 2
            height: Math.max(10, hint.height - 12)
            radius: 1
            color: hint.toneColor
        }
        Text {
            id: hintGlyph
            x: 12
            anchors.verticalCenter: parent.verticalCenter
            text: hint.kind === "bad" ? "!" : "·"
            textFormat: Text.PlainText
            color: hint.toneColor
            font.pixelSize: 12
            font.weight: Font.Bold
        }
        Text {
            id: hintText
            x: hintGlyph.x + hintGlyph.implicitWidth + 8
            anchors.verticalCenter: parent.verticalCenter
            width: Math.max(0, hint.width - x - 12)
            text: hint.text
            textFormat: Text.PlainText
            color: hint.kind === "bad" ? Shell.theme.danger
                                      : hint.kind === "warn" ? Shell.theme.warning
                                      : Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontMicro
            elide: Text.ElideRight
            wrapMode: Text.NoWrap
            ToolTip.visible: truncated && hintHover.hovered
            ToolTip.text: hint.text
            HoverHandler { id: hintHover }
        }
    }
    // 条透明度承载真实播放进度（player.positionRatio）；未生成时整体压暗
    component WaveStrip: Rectangle {
        id: wave
        property bool hasResult: false
        property real ratio: 0
        Layout.fillWidth: true
        implicitHeight: 44
        radius: 4
        color: Shell.theme.surfaceAlt
        Item {
            id: waveBars
            x: 9
            y: 9
            width: Math.max(0, wave.width - 18)
            height: 26
            clip: true
            readonly property int barCount: Math.max(0, Math.floor(waveBars.width / 5))
            Repeater {
                model: waveBars.barCount
                delegate: Rectangle {
                    required property int index
                    x: index * 5
                    width: 2
                    height: waveBars.height
                    radius: 1
                    color: Shell.theme.accent
                    opacity: !wave.hasResult ? 0.30
                             : (index * 5) <= wave.ratio * waveBars.width ? 0.95 : 0.45
                }
            }
        }
        // 未生成态：稿里波形区不是空白，给一句友好提示（不伪造波形数据，条仍是装饰纹理）
        Text {
            anchors.centerIn: parent
            visible: !wave.hasResult
            text: qsTr("生成试听后在这里播放")
            textFormat: Text.PlainText
            color: Shell.theme.textDisabled
            font.pixelSize: 12
        }
    }

    FolderDialog {
        id: exportDialog
        title: page.t("flow.infer.export_pick")
        onAccepted: Shell.infer.startExport(selectedFolder)
    }

    // 旧功能收纳层：里没有合成参数/参考卡片面板，收进页头「更多设置」弹层（不进主版式）
    Popup {
        id: moreSettings
        objectName: "inferMoreSettings"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(460, (parent ? parent.width : 508) - 48)
        height: Math.min(560, (parent ? parent.height : 608) - 48)
        padding: 0
        modal: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        background: Rectangle {
            radius: Shell.theme.radiusLg
            color: Shell.theme.surface
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: 0
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                Text {
                    x: 16
                    anchors.verticalCenter: parent.verticalCenter
                    text: qsTr("更多设置")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontCaption
                    font.weight: Font.DemiBold
                }
                Text {
                    anchors.right: parent.right
                    anchors.rightMargin: 16
                    anchors.verticalCenter: parent.verticalCenter
                    text: qsTr("关闭")
                    textFormat: Text.PlainText
                    color: closeHover.hovered ? Shell.theme.accent : Shell.theme.accentText
                    font.pixelSize: 11
                    font.weight: Font.DemiBold
                    HoverHandler { id: closeHover }
                    MouseArea {
                        anchors.fill: parent
                        anchors.margins: -4
                        cursorShape: Qt.PointingHandCursor
                        onClicked: moreSettings.close()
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
            ScrollView {
                id: moreScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                ColumnLayout {
                    x: 16
                    width: Math.max(0, moreScroll.availableWidth - 32)
                    spacing: 14
                    Text {
                        Layout.fillWidth: true
                        text: page.t("flow.synth.title")
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        font.weight: Font.DemiBold
                    }
                    Caption { text: page.t("flow.synth.note") }
                    Repeater {
                        model: Shell.infer.synthesis
                        delegate: ColumnLayout {
                            required property int index
                            readonly property int synthRow: index
                            required property string fieldKey
                            required property string fieldLabel
                            required property string fieldValue
                            required property int fieldKind
                            required property var fieldChoices
                            required property int fieldChoiceIndex
                            Layout.fillWidth: true
                            spacing: 4
                            Caption { text: fieldLabel }
                            FxTextField {
                                visible: fieldKind !== 2 && fieldKind !== 3
                                Layout.fillWidth: true
                                text: fieldValue
                                onTextEdited: Shell.infer.setSynthesisValue(synthRow, text)
                            }
                            FxSwitch {
                                visible: fieldKind === 2
                                checked: fieldValue === "1"
                                onToggled: Shell.infer.toggleSynthesisBool(synthRow)
                            }
                            FxComboBox {
                                visible: fieldKind === 3
                                Layout.fillWidth: true
                                model: fieldChoices
                                label: fieldChoices[fieldChoiceIndex] || ""
                                currentIndex: fieldChoiceIndex
                                onActivated: Shell.infer.selectSynthesisChoice(synthRow, index)
                            }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Caption { text: page.t("flow.cpufast.label") + "\n" + Shell.infer.cpufastNote }
                        FxSwitch {
                            objectName: "inferCpufastSwitch"
                            checked: Shell.infer.cpufastChecked
                            enabled: Shell.infer.cpufastSelectable
                            onToggled: Shell.infer.setCpufast(on)
                        }
                    }
                    HintCard {
                        kind: "bad"
                        text: Shell.infer.synthesisErrorLabel
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Item { Layout.fillWidth: true }
                        FxButton {
                            objectName: "inferSynthesisRevert"
                            compact: true
                            label: page.t("flow.synth.revert")
                            enabled: Shell.infer.synthesisDirty
                            onActivated: Shell.infer.revertSynthesis()
                        }
                        FxButton {
                            objectName: "inferSynthesisSave"
                            compact: true
                            label: page.t("flow.synth.save")
                            enabled: Shell.infer.canSaveSynthesis
                            onActivated: Shell.infer.saveSynthesis()
                        }
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 1
                        color: Shell.theme.border
                    }
                    Text {
                        Layout.fillWidth: true
                        text: page.t("flow.infer.reference")
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        font.weight: Font.DemiBold
                    }
                    ListView {
                        id: refList
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(180, count * 30)
                        visible: count > 0
                        clip: true
                        spacing: 2
                        model: Shell.infer.refs
                        ScrollBar.vertical: VScrollBar { compact: true }
                        delegate: Rectangle {
                            required property int index
                            required property string nameLabel
                            required property string durationLabel
                            required property string textLabel
                            width: refList.width
                            height: 28
                            radius: Shell.theme.radiusSm
                            color: index === Shell.infer.selectedRef ? Shell.theme.tint
                                   : refHover.hovered ? Shell.theme.hover : "transparent"
                            activeFocusOnTab: true
                            Keys.onReturnPressed: Shell.infer.selectRef(index)
                            TapHandler { onTapped: Shell.infer.selectRef(index) }
                            HoverHandler { id: refHover }
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 8
                                spacing: 10
                                Text {
                                    text: nameLabel
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: 11
                                    font.family: "Consolas"
                                    Layout.preferredWidth: 96
                                    elide: Text.ElideMiddle
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: textLabel
                                    textFormat: Text.PlainText
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                }
                                Text {
                                    text: durationLabel
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: 11
                                    font.family: "Consolas"
                                }
                            }
                        }
                    }
                    Item { Layout.preferredHeight: 4 }
                }
            }
        }
    }

    // 页面骨架：边距 28 / 顶 22 / 底 16（.page），页头 46 + 14 间距（.pghead）
    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: 28
        anchors.rightMargin: 28
        anchors.topMargin: 22
        anchors.bottomMargin: 16
        spacing: 0

        // 页头
        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: 46
            RowLayout {
                anchors.fill: parent
                anchors.bottomMargin: 12
                spacing: 10
                Item {
                    id: inferBack
                    visible: !page.embedded
                    objectName: "inferBackToTraining"
                    Layout.preferredWidth: inferBackText.implicitWidth
                    Layout.preferredHeight: 24
                    Text {
                        id: inferBackText
                        anchors.centerIn: parent
                        text: "← " + (Shell.client.patchProject ? qsTr("语音包更新") : qsTr("工作流"))
                        textFormat: Text.PlainText
                        color: backHover.hovered ? Shell.theme.accentText : Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        font.weight: Font.DemiBold
                    }
                    HoverHandler { id: backHover }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: Shell.showProjectOverview()
                    }
                }
                Rectangle {
                    visible: !page.embedded
                    Layout.preferredWidth: 1
                    Layout.preferredHeight: 13
                    color: Shell.theme.border
                    Layout.alignment: Qt.AlignVCenter
                }
                Text {
                    // 页头左侧组：返回 · 分隔 · 标题 · 状态 pill（标题右 10px）；动作靠弹性空白推到最右
                    Layout.maximumWidth: Math.min(implicitWidth, Math.max(0, parent.width * 0.55))
                    text: page.t("project.workspace.canvas.station.audition")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 15
                    font.weight: Font.Bold
                    elide: Text.ElideRight
                }
                Pill {
                    kind: Shell.infer.busy ? "on" : (Shell.infer.hasResult ? "done" : "neutral")
                    text: page.statusLine
                }
                Item { Layout.fillWidth: true }
                // 旧功能收纳：合成参数 / 参考卡片 → 页头 11px「更多设置」文字链 + 弹层
                Item {
                    id: moreSettingsLink
                    objectName: "inferParametersToggle"
                    Layout.preferredWidth: moreSettingsText.implicitWidth + 8
                    Layout.preferredHeight: 24
                    Text {
                        id: moreSettingsText
                        anchors.centerIn: parent
                        text: qsTr("更多设置")
                        textFormat: Text.PlainText
                        color: moreSettingsHover.hovered ? Shell.theme.accent : Shell.theme.accentText
                        font.pixelSize: 11
                        font.weight: Font.DemiBold
                    }
                    HoverHandler { id: moreSettingsHover }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: moreSettings.open()
                    }
                }
                FxButton {
                    objectName: "inferReloadButton"
                    tier: "header"
                    label: page.t("flow.infer.reload")
                    enabled: Shell.infer.hasSession
                    onActivated: Shell.infer.reload()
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

        FailureBar {
            Layout.fillWidth: true
            readonly property bool entryFailed: Shell.workspaceError !== ""
            visible: entryFailed || Shell.infer.errorLabel !== "" || Shell.failurePreview
            text: entryFailed ? Shell.workspaceError
                  : Shell.failurePreview ? page.t("flow.fail.infer") : Shell.infer.errorLabel
            actionLabel: entryFailed ? page.t("settings.retry")
                         : Shell.failurePreview ? I18n.homeClose : page.t("flow.infer.reload")
            onActionTriggered: entryFailed ? Shell.showProduction()
                               : Shell.failurePreview ? Shell.setFailurePreview(false)
                                                      : Shell.infer.reload()
        }

        Item { Layout.preferredHeight: 14 }

        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 16

            // 左栏：GPT / SoVITS 权重 + 组合
            ScrollView {
                id: editorScroll
                objectName: "inferEditorScroll"
                Layout.preferredWidth: 320
                Layout.minimumWidth: 280
                Layout.maximumWidth: 320
                Layout.fillHeight: true
                contentWidth: availableWidth
                clip: true
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                ColumnLayout {
                    width: editorScroll.availableWidth
                    spacing: 12

                    // GPT 权重：卡头「N 个可用」+ 34px 单选行
                    Card {
                        id: gptCard
                        title: qsTr("GPT 权重")
                        meta: qsTr("%1 个可用").arg(page.gptRows.length)
                        bodyPadH: 0
                        bodyPadTop: 0
                        bodyPadBottom: page.gptRows.length > 0 ? 0 : 12
                        bodyGap: 0
                        Repeater {
                            model: page.gptRows
                            delegate: WeightRow {
                                required property int index
                                required property var modelData
                                role: "gpt"
                                modelId: modelData ? modelData.id : ""
                                fileName: page.fileNameOf(modelData ? modelData.path : "")
                                metaText: {
                                    const clock = page.clockOf(modelData ? modelData.created_at : "")
                                    if (index === 0) return clock !== "" ? clock + " · " + qsTr("最新") : qsTr("最新")
                                    return clock
                                }
                                chosen: modelData && modelData.id === page.selectedGptId
                                selectable: page.modelsSelectable
                                onPicked: function (pRole, pId) { page.selectWeight(pRole, pId) }
                            }
                        }
                        Caption {
                            visible: page.gptRows.length === 0
                            text: page.t("flow.infer.no_model")
                            Layout.leftMargin: 14
                            Layout.rightMargin: 14
                            Layout.topMargin: 4
                        }
                    }

                    // SoVITS 权重
                    Card {
                        id: sovitsCard
                        title: qsTr("SoVITS 权重")
                        meta: qsTr("%1 个可用").arg(page.sovitsRows.length)
                        bodyPadH: 0
                        bodyPadTop: 0
                        bodyPadBottom: page.sovitsRows.length > 0 ? 0 : 12
                        bodyGap: 0
                        Repeater {
                            model: page.sovitsRows
                            delegate: WeightRow {
                                required property int index
                                required property var modelData
                                role: "sovits"
                                modelId: modelData ? modelData.id : ""
                                fileName: page.fileNameOf(modelData ? modelData.path : "")
                                metaText: {
                                    const clock = page.clockOf(modelData ? modelData.created_at : "")
                                    if (index === 0) return clock !== "" ? clock + " · " + qsTr("最新") : qsTr("最新")
                                    return clock
                                }
                                chosen: modelData && modelData.id === page.selectedSovitsId
                                selectable: page.modelsSelectable
                                onPicked: function (pRole, pId) { page.selectWeight(pRole, pId) }
                            }
                        }
                        Caption {
                            visible: page.sovitsRows.length === 0
                            text: page.t("flow.infer.no_model")
                            Layout.leftMargin: 14
                            Layout.rightMargin: 14
                            Layout.topMargin: 4
                        }
                    }

                    Card {
                        title: page.t("home.flow.combine")
                        meta: page.pairChosen ? qsTr("已选定") : qsTr("未选定")
                        metaColor: page.pairChosen ? Shell.theme.success : Shell.theme.textSecondary
                        Kv {
                            label: qsTr("GPT")
                            value: page.gptChosen.path ? page.fileNameOf(page.gptChosen.path) : qsTr("未选择")
                        }
                        Kv {
                            label: qsTr("SoVITS")
                            value: page.sovitsChosen.path ? page.fileNameOf(page.sovitsChosen.path) : qsTr("未选择")
                        }
                        Caption { text: page.t("project.workspace.canvas.hint.audition") }
                        // 权重组合不可用：提示卡（控制器原文），不出现裸红字
                        HintCard {
                            kind: "warn"
                            text: Shell.infer.modelSelectionError
                        }
                        Caption {
                            visible: page.externalConfigured
                            text: page.t("flow.models.external.source")
                        }
                    }

                    Card {
                        objectName: "inferReferenceCard"
                        title: qsTr("当前说话人参考卡")
                        meta: Shell.infer.hasCard ? page.languageLabel(
                            ({ja:"jp", all_ja:"jp", all_zh:"zh"})[Shell.infer.referenceLanguage] || Shell.infer.referenceLanguage) : ""
                        FxComboBox {
                            objectName: "inferCardCombo"
                            Layout.fillWidth: true
                            model: Shell.infer.cardNames
                            visible: model.length > 1
                            label: Shell.infer.cardLabel
                            currentIndex: Shell.infer.selectedCard + 1
                            onActivated: Shell.infer.selectCard(index - 1)
                        }
                        Caption {
                            objectName: "inferReferenceText"
                            color: Shell.infer.hasCard ? Shell.theme.text : Shell.theme.textSecondary
                            text: Shell.infer.hasCard ? Shell.infer.cardText
                                : Shell.infer.cardNames.length === 1
                                  ? qsTr("暂无参考卡。可在参考卡设置中添加，也可使用标注样本。")
                                  : page.t("flow.infer.card_hint")
                            wrapMode: Text.Wrap
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            FxButton {
                                objectName: "inferPreviewCard"
                                compact: true
                                Layout.preferredWidth: 90
                                visible: Shell.infer.hasCard
                                label: Shell.infer.cardPreview.playing ? qsTr("暂停") : qsTr("试听参考音")
                                onActivated: Shell.infer.toggleCardPreview()
                            }
                            Item { Layout.fillWidth: true }
                            FxButton {
                                objectName: "inferManageCards"
                                compact: true
                                label: qsTr("参考卡设置")
                                enabled: Shell.infer.hasSession
                                onActivated: Shell.infer.openReferenceManager()
                            }
                        }
                        HintCard {
                            kind: "warn"
                            text: Shell.infer.cardPreview.lastErrorCode
                                  ? Shell.infer.cardPreview.lastErrorDetail || page.t("flow.infer.result_unplayable") : ""
                        }
                    }

                }
            }

            // 中栏：试听（单行输入 + 内联生成 + 波形 + 播放 + 最近试听）
            Card {
                id: auditionCard
                Layout.fillWidth: true
                Layout.fillHeight: true
                bodyFill: true
                title: qsTr("试听")
                meta: qsTr("用当前组合合成一句")

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    FxTextField {
                        id: targetField
                        objectName: "inferTargetText"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 36
                        font.pixelSize: 13
                        text: Shell.infer.targetText
                        placeholderText: page.t("flow.infer.target_hint")
                        onTextEdited: Shell.infer.setTargetText(text)
                        onAccepted: if (Shell.infer.canGenerate) Shell.infer.generate()
                    }
                    PrimaryButton {
                        objectName: "inferStartButton"
                        tier: "footer"
                        label: qsTr("生成试听")
                        enabled: Shell.infer.canGenerate
                        onActivated: Shell.failurePreview
                                     ? Shell.setFailurePreview(false) : Shell.infer.generate()
                    }
                }

                Caption {
                    Layout.fillWidth: true
                    text: page.referenceLine
                    elide: Text.ElideRight
                    maximumLineCount: 1
                }

                // .player：1px 边 + 10/12 内边距，波形 44 + 控制行 28
                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 100
                    radius: Shell.theme.radiusMd
                    color: Shell.theme.surface
                    border.width: 1
                    border.color: Shell.theme.border
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 10
                        spacing: 8
                        WaveStrip {
                            hasResult: Shell.infer.hasResult
                            ratio: page.playedRatio
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 10
                            FxButton {
                                objectName: "inferPlayResult"
                                compact: true
                                label: Shell.infer.player.playing ? "■ " + I18n.audioPause
                                                                  : "▶ " + I18n.audioPlay
                                enabled: Shell.infer.hasResult
                                onActivated: Shell.infer.togglePlay()
                            }
                            Text {
                                text: page.positionText
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: 11
                                font.family: "Consolas"
                            }
                            Item { Layout.fillWidth: true }
                            Pill {
                                kind: Shell.infer.busy ? "on" : Shell.infer.hasResult ? "done" : "neutral"
                                text: Shell.infer.busy ? page.t("flow.infer.generating")
                                    : Shell.infer.hasResult ? qsTr("已生成") : qsTr("尚未生成")
                            }
                        }
                    }
                }

                ProgressBar {
                    Layout.fillWidth: true
                    visible: Shell.infer.busy
                    from: 0
                    to: 1
                    value: Shell.infer.progress
                }
                // 播放失败/缺文件：提示卡，不出现裸错误文本
                HintCard {
                    objectName: "inferResultPlaybackError"
                    kind: "bad"
                    text: Shell.infer.resultMissing ? page.t("flow.infer.result_missing")
                        : Shell.infer.player.lastErrorCode
                          ? (Shell.infer.player.lastErrorDetail || page.t("flow.infer.result_unplayable")) : ""
                }                Caption { visible: Shell.infer.hasResult; text: Shell.infer.resultMeta }

                // .hist：分隔线 + 10px 大写标题 + 28px 行（时间 / 文本 / 橙色播放链接）
                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: Shell.theme.border
                }
                Text {
                    Layout.fillWidth: true
                    text: qsTr("最近试听")
                    textFormat: Text.PlainText
                    color: Shell.theme.textDisabled
                    font.pixelSize: 10
                    font.weight: Font.Bold
                    font.letterSpacing: 0.6
                }
                Caption {
                    visible: Shell.infer.history.count === 0
                    text: page.t("flow.infer.no_history")
                }
                ListView {
                    id: historyList
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 60
                    clip: true
                    spacing: 0
                    model: Shell.infer.history
                    ScrollBar.vertical: VScrollBar { compact: true }
                    delegate: Rectangle {
                        required property int index
                        required property string timeLabel
                        required property string statusLabel
                        required property string outputPath
                        required property string modelLabel
                        required property bool failed
                        width: historyList.width
                        height: 28
                        color: historyHover.hovered ? Shell.theme.hover : "transparent"
                        activeFocusOnTab: true
                        Keys.onReturnPressed: Shell.infer.playResult(index)
                        TapHandler { onTapped: Shell.infer.playResult(index) }
                        HoverHandler { id: historyHover }
                        ToolTip.visible: historyHover.hovered
                        ToolTip.text: statusLabel + "\n" + modelLabel + "\n" + outputPath
                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 2
                            anchors.rightMargin: 2
                            spacing: 10
                            Text {
                                text: timeLabel
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: 11
                                font.family: "Consolas"
                            }
                            Text {
                                Layout.fillWidth: true
                                text: page.fileNameOf(outputPath) || statusLabel
                                textFormat: Text.PlainText
                                color: failed ? Shell.theme.failure : Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                elide: Text.ElideMiddle
                            }
                            Text {
                                text: I18n.audioPlay
                                textFormat: Text.PlainText
                                color: Shell.theme.accent
                                font.pixelSize: 11
                            }
                        }
                    }
                }
            }

            // 右栏：下一步 + 导出/会话（既有能力）+ 整栏宽主 CTA
            ColumnLayout {
                id: resultColumn
                Layout.preferredWidth: 280
                Layout.minimumWidth: 280
                // 固定宽度三件套必须写全
                Layout.maximumWidth: 280
                Layout.fillHeight: true
                spacing: 12
                ScrollView {
                    id: resultScroll
                    objectName: "inferResultScroll"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    contentWidth: availableWidth
                    clip: true
                    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                    ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                    ColumnLayout {
                        width: resultScroll.availableWidth
                        spacing: 12

                        // “下一步”卡（稿：项目语种 / 槽位 / 说明）
                        Card {
                            title: page.t("flow.next.label")
                            Kv {
                                label: qsTr("项目语种")
                                value: page.languageLabel(Shell.client.openedLanguage)
                                monoValue: false
                            }
                            Kv {
                                label: page.t("project.workspace.slots")
                                value: page.formatCount(Shell.client.openedCompletion
                                                        && Shell.client.openedCompletion.total !== undefined
                                                        ? Shell.client.openedCompletion.total
                                                        : Shell.air.totalSlotCount > 0 ? Shell.air.totalSlotCount : "")
                            }
                            Caption { text: qsTr("进入音频制作后，当前组合成为默认模型。") }
                        }

                        // 既有能力（稿子无）：导出成品 —— 卡头 11px 文字链 + 一行输出路径，不放大按钮
                        Card {
                            title: page.t("flow.infer.export")
                            meta: Shell.infer.exportStatus
                            Kv {
                                label: page.t("flow.field.output")
                                value: Shell.infer.outputLabel
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 14
                                TextLink {
                                    objectName: "inferExportButton"
                                    text: Shell.infer.exporting ? qsTr("导出中…") : page.t("flow.infer.export")
                                    enabledLink: !Shell.infer.exporting && Shell.infer.canExport
                                    onActivated: exportDialog.open()
                                }
                                TextLink {
                                    objectName: "inferExportCancelButton"
                                    visible: Shell.infer.exporting
                                    text: page.t("flow.infer.export_cancel")
                                    onActivated: Shell.infer.cancelExport()
                                }
                                Item { Layout.fillWidth: true }
                                TextLink {
                                    objectName: "inferOpenDirButton"
                                    text: page.t("flow.infer.open_dir")
                                    enabledLink: Shell.infer.outputDirectory !== ""
                                    onActivated: Shell.openLocalPath(Shell.infer.outputDirectory)
                                }
                                TextLink {
                                    objectName: "inferExportOpenButton"
                                    visible: Shell.infer.exportedPath !== ""
                                    text: page.t("flow.infer.export_open")
                                    onActivated: Shell.openLocalPath(Shell.infer.exportedPath)
                                }
                            }
                        }

                        // 既有能力（稿子无）：本次生成快照 → 折叠卡（默认收起，只留 40px 卡头 + 文字链）
                        Card {
                            title: page.t("flow.infer.settings_sub")
                            headerLink: page.snapshotExpanded ? qsTr("收起") : qsTr("展开")
                            onHeaderLinkTriggered: page.snapshotExpanded = !page.snapshotExpanded
                            bodyPadTop: 0
                            bodyPadBottom: 0
                            ColumnLayout {
                                visible: page.snapshotExpanded
                                Layout.fillWidth: true
                                Layout.topMargin: 10
                                Layout.bottomMargin: 10
                                spacing: 8
                                FxStatusDot {
                                    state: Shell.infer.canRelease ? "ready" : "idle"
                                    text: Shell.infer.sessionLabel
                                }
                                Caption { text: Shell.infer.sessionHint; visible: Shell.infer.canRelease && text !== "" }
                                TextLink {
                                    objectName: "inferSessionReleaseButton"
                                    text: page.t("flow.infer.release")
                                    enabledLink: Shell.infer.canRelease
                                    onActivated: Shell.infer.releaseSession()
                                }
                            }
                        }
                    }
                }
                // 主 CTA：右栏底部整栏宽橙色实心
                PrimaryButton {
                    objectName: "modelPreviewToProduction"
                    tier: "footer"
                    Layout.fillWidth: true
                    label: page.t("workbench.enter_production")
                    enabled: Shell.client.openedPath !== ""
                    onActivated: Shell.showProduction()
                }
            }
        }
    }
}
