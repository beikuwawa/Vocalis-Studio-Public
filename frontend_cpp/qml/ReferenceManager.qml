// 参考管理：两页管理器 —— 卡片库 + 编辑卡片
import QtQuick
import QtQuick.Window
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes
import QtQuick.Dialogs as Dialogs
import Vocalis 1.0

Window {
    id: window
    required property var controller
    width: 1180
    height: 820
    minimumWidth: 620
    minimumHeight: 480
    color: Shell.theme.surface
    flags: Qt.Dialog
    modality: Qt.WindowModal
    visible: controller.active
    title: tr("reference.manage")
    readonly property var languageCodes: ["all_zh", "en", "all_ja"].indexOf(controller.language) >= 0 || !controller.language
        ? ["all_zh", "en", "all_ja"] : ["all_zh", "en", "all_ja", controller.language]
    readonly property var languageLabels: {
        const out = []
        for (let i = 0; i < languageCodes.length; ++i) out.push(window.langCode(languageCodes[i]))
        return out
    }
    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }
    function trf(key, params) { return I18n.language !== "" ? I18n.text(key, params) : "" }
    // 卡片元信息的两段：语言短码 + 「3.42 秒」
    function langCode(value) {
        if (value === "all_zh" || value === "zh") return "zh"
        if (value === "all_ja" || value === "ja" || value === "jp") return "ja"
        if (value === "all_ko") return "ko"
        if (value === "all_yue") return "yue"
        if (value === "auto_yue") return "auto"
        return value || ""
    }
    function secondsLabel(seconds) {
        const value = Number(seconds)
        if (!(value > 0)) return ""
        return window.trf("production.batch.duration", { seconds: value.toFixed(2) })
    }
    // 编辑页参考音频的时长：控制器给的是「5.000 s」，展示统一走本地化「5.00 秒」
    function audioDurationLabel() {
        const value = parseFloat(controller.audioDuration)
        return isNaN(value) ? "" : window.secondsLabel(value)
    }
    function cardMeta(card) {
        const lang = window.langCode(card.prompt_lang)
        const dur = window.secondsLabel(card.duration_seconds)
        return dur === "" ? lang : (lang === "" ? dur : lang + " · " + dur)
    }
    // 底栏提示复用既有键的正文第二行（reference.empty 含两行），不新增 i18n 条目
    function libraryNote() {
        const parts = window.tr("reference.empty").split("\n")
        return parts.length > 1 ? parts[parts.length - 1] : ""
    }
    onClosing: function(close) {
        if (!controller.active) return
        close.accepted = false
        controller.requestClose()
    }
    property real libraryScroll: 0
    property var expandedCards: ({})
    // 窄窗（<1000）两列改成上下堆叠（左在上、右在下），整页可滚动
    readonly property bool wideEditor: width >= 1000
    Connections {
        target: controller
        function onLibraryAboutToChange() { window.libraryScroll = library.contentY }
        function onCardsChanged() {
            Qt.callLater(function() {
                let selected = -1
                for (let row = 0; row < controller.cards.length; ++row)
                    if (controller.cards[row].id === controller.focusCard) selected = row
                if (selected >= 0) library.positionViewAtIndex(selected, ListView.Contain)
                else library.contentY = window.libraryScroll
            })
        }
    }

    Dialogs.FileDialog {
        id: audioDialog
        title: window.tr("reference.choose_audio")
        fileMode: Dialogs.FileDialog.OpenFile
        onAccepted: controller.chooseAudio(selectedFile.toString())
    }

    // 基础件
    component RButton: Rectangle {
        id: rb
        property string label: ""
        property bool primary: false
        signal activated()
        implicitWidth: rbLabel.implicitWidth + 22
        implicitHeight: 30
        radius: Shell.theme.radiusMd
        opacity: enabled ? 1 : 0.45
        color: !rb.enabled ? Shell.theme.surfaceAlt
             : rb.primary ? (rbHover.hovered || rbPointer.containsPress ? Shell.theme.accentHover : Shell.theme.accent)
             : (rbHover.hovered ? Shell.theme.tint : Shell.theme.surface)
        border.width: 1
        border.color: !rb.enabled ? Shell.theme.border
                    : rb.primary ? Shell.theme.accent : Shell.theme.borderStrong
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: rb.label
        HoverHandler { id: rbHover }
        Text {
            id: rbLabel
            anchors.centerIn: parent
            text: rb.label
            textFormat: Text.PlainText
            color: !rb.enabled ? Shell.theme.textDisabled
                 : rb.primary ? Shell.theme.onAccent : Shell.theme.text
            font.pixelSize: 12
            font.weight: Font.DemiBold
        }
        MouseArea {
            id: rbPointer
            anchors.fill: parent
            enabled: rb.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: { rb.forceActiveFocus(); rb.activated() }
        }
        Keys.onPressed: function (event) {
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                rb.activated(); event.accepted = true
            }
        }
    }
    component RLabel: Text {
        font.pixelSize: 10
        color: Shell.theme.textDisabled
        textFormat: Text.PlainText
    }
    component RField: TextField {
        id: rf
        implicitHeight: 32
        leftPadding: 10
        rightPadding: 10
        topPadding: 0
        bottomPadding: 0
        verticalAlignment: TextInput.AlignVCenter
        font.pixelSize: 12
        color: Shell.theme.text
        placeholderTextColor: Shell.theme.textDisabled
        selectionColor: Shell.theme.tint
        selectedTextColor: Shell.theme.text
        selectByMouse: true
        background: Rectangle {
            radius: 7
            color: Shell.theme.surface
            border.width: 1
            border.color: rf.activeFocus ? Shell.theme.accent : Shell.theme.borderStrong
        }
    }
    component RNote: Text {
        font.pixelSize: 12
        color: Shell.theme.textDisabled
        lineHeight: 1.55
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
    }
    // 米色说明盒（）：surface-2 底 + 1px 描边 + r9 + padding 11
    component RBox: Rectangle {
        id: box
        default property alias content: boxCol.data
        Layout.fillWidth: true
        implicitHeight: boxCol.implicitHeight + 22
        radius: 9
        color: Shell.theme.surfaceAlt
        border.width: 1
        border.color: Shell.theme.border
        data: [
            ColumnLayout {
                id: boxCol
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 11
                spacing: 8
            }
        ]
    }
    // 44px 波形缩略图（.rf-wave）：surface-2 圆角条 + 2px 橙色竖条
    component WaveThumb: Rectangle {
        id: wave
        property string seed: ""
        readonly property var bars: {
            const n = Math.max(6, Math.floor(width / 3))
            let h = 2166136261
            const s = seed
            for (let i = 0; i < s.length; ++i) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619) >>> 0 }
            const out = []
            for (let i = 0; i < n; ++i) {
                const t = i / n
                const env = Math.abs(Math.sin(t * (9 + (h % 7)) + (h % 5)))
                            * (0.3 + 0.7 * Math.abs(Math.sin(t * 2.6)))
                out.push({ h: Math.max(3, env * (height - 8)), a: 0.45 + env * 0.55 })
            }
            return out
        }
        implicitHeight: 44
        radius: 6
        color: Shell.theme.surfaceAlt
        clip: true
        Row {
            id: waveRow
            anchors.centerIn: parent
            height: parent.height
            spacing: 1
            Repeater {
                model: wave.bars
                delegate: Rectangle {
                    required property var modelData
                    readonly property int barHeight: Math.round(modelData.h)
                    width: 2
                    height: barHeight
                    y: (waveRow.height - barHeight) / 2
                    radius: 1
                    color: Shell.theme.accent
                    opacity: modelData.a
                }
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // 页头（.rf-wh）：50px，标题 + 右侧动作
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 50
            color: Shell.theme.surface
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 18
                anchors.rightMargin: 18
                spacing: 10
                Text {
                    Layout.fillWidth: true
                    text: controller.editor
                          ? window.tr(controller.editingExisting ? "reference.edit" : "reference.new_title")
                          : window.tr("reference.manage")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 14
                    font.weight: Font.Bold
                    elide: Text.ElideRight
                }
                RButton {
                    objectName: "referenceBack"
                    label: window.tr("reference.back")
                    enabled: !controller.busy
                    onActivated: {
                        if (controller.editor) controller.back()
                        else controller.requestClose()
                    }
                }
                RButton {
                    objectName: "referenceNew"
                    visible: !controller.editor
                    primary: true
                    label: window.tr("reference.new")
                    enabled: !controller.busy && !controller.locked
                    onActivated: controller.newCard()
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

        // 生成任务运行中：卡片库只读（稿 62-reference-locked）
        FxBanner {
            Layout.fillWidth: true
            Layout.leftMargin: 18
            Layout.rightMargin: 18
            Layout.topMargin: 12
            visible: controller.locked && !controller.editor
            tone: "warn"
            text: window.tr("reference.locked")
        }
        FxBanner {
            Layout.fillWidth: true
            Layout.leftMargin: 18
            Layout.rightMargin: 18
            Layout.topMargin: 12
            visible: controller.error !== ""
            tone: "danger"
            text: controller.error
        }

        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: controller.editor ? 1 : 0

            // 卡片库（.rf-grid）
            Item {
                ColumnLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 18
                    anchors.rightMargin: 18
                    anchors.topMargin: 16
                    spacing: 12
                    Text {
                        Layout.fillWidth: true
                        visible: controller.cards.length > 0
                        text: window.tr("reference.double_click")
                        textFormat: Text.PlainText
                        color: Shell.theme.textDisabled
                        font.pixelSize: 12
                    }
                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        // 空态（稿 62-reference-empty）：居中虚线圆 + 两行说明
                        ColumnLayout {
                            anchors.centerIn: parent
                            spacing: 10
                            visible: controller.cards.length === 0 && !controller.busy
                            Rectangle {
                                Layout.alignment: Qt.AlignHCenter
                                width: 44
                                height: 44
                                radius: 22
                                color: "transparent"
                                border.width: 1
                                border.color: Shell.theme.borderStrong
                            }
                            Text {
                                Layout.alignment: Qt.AlignHCenter
                                text: window.tr("reference.empty")
                                textFormat: Text.PlainText
                                color: Shell.theme.textDisabled
                                font.pixelSize: 12
                                lineHeight: 1.6
                                horizontalAlignment: Text.AlignHCenter
                            }
                        }
                        Text {
                            anchors.top: parent.top
                            visible: controller.busy && controller.cards.length === 0
                            text: window.tr("reference.loading")
                            color: Shell.theme.textSecondary
                        }
                        GridView {
                            id: library
                            objectName: "referenceLibrary"
                            anchors.fill: parent
                            visible: controller.cards.length > 0
                            clip: true
                            cellWidth: Math.max(200, Math.floor(width / 3))
                            cellHeight: 177
                            model: controller.cards
                            ScrollBar.vertical: VScrollBar { }
                            delegate: Rectangle {
                                id: tile
                                objectName: "referenceCardRow"
                                required property var modelData
                                property bool expanded: window.expandedCards[modelData.id] === true
                                property var previewPlayer: expanded ? controller.previewPlayer(modelData.id) : null
                                readonly property bool dimmed: controller.locked
                                width: library.cellWidth - 12
                                height: 165
                                radius: 11
                                color: Shell.theme.surface
                                border.width: 1
                                border.color: cardHover.hovered && !tile.dimmed ? Shell.theme.accent
                                            : Shell.theme.border
                                opacity: tile.dimmed ? 0.55 : 1
                                HoverHandler { id: cardHover }
                                ColumnLayout {
                                    anchors.fill: parent
                                    anchors.margins: 12
                                    spacing: 9
                                    // 名称 + 试听展开 + 删除角标（稿：名称左、12px × 右上）
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 6
                                        Text {
                                            Layout.fillWidth: true
                                            text: tile.modelData.name
                                            textFormat: Text.PlainText
                                            color: Shell.theme.text
                                            font.pixelSize: 13
                                            font.weight: Font.Bold
                                            elide: Text.ElideRight
                                        }
                                        Item {
                                            objectName: "referenceExpand"
                                            width: 18
                                            height: 18
                                            visible: !tile.dimmed
                                            activeFocusOnTab: true
                                            Accessible.role: Accessible.Button
                                            Accessible.name: window.tr("reference.audition")
                                            Text {
                                                anchors.centerIn: parent
                                                text: "›"
                                                rotation: tile.expanded ? 90 : 0
                                                color: tile.expanded ? Shell.theme.accentText : Shell.theme.textSecondary
                                                font.pixelSize: 14
                                                Behavior on rotation {
                                                    NumberAnimation { duration: Shell.theme.animationsEnabled ? Math.min(160, Shell.theme.durationFast) : 0 }
                                                }
                                            }
                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: {
                                                    let next = Object.assign({}, window.expandedCards)
                                                    next[tile.modelData.id] = !tile.expanded
                                                    window.expandedCards = next
                                                    if (!tile.expanded) controller.loadPreview(tile.modelData.id)
                                                    else controller.stopPreview(tile.modelData.id)
                                                }
                                            }
                                        }
                                        Item {
                                            objectName: "referenceDelete"
                                            width: 18
                                            height: 18
                                            visible: !tile.dimmed
                                            activeFocusOnTab: true
                                            Accessible.role: Accessible.Button
                                            Accessible.name: window.tr("reference.delete")
                                            Text {
                                                anchors.centerIn: parent
                                                text: "×"
                                                color: deleteHover.hovered ? Shell.theme.danger : Shell.theme.textDisabled
                                                font.pixelSize: 12
                                            }
                                            HoverHandler { id: deleteHover }
                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: controller.requestRemove(tile.modelData.id)
                                            }
                                        }
                                    }
                                    // 卡片主体：波形 + 两行文本；单击不动作，双击进编辑（稿：双击编辑）
                                    Item {
                                        objectName: "referenceCardBody"
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true
                                        ColumnLayout {
                                            anchors.fill: parent
                                            spacing: 9
                                            WaveThumb {
                                                Layout.fillWidth: true
                                                seed: String(tile.modelData.id || tile.modelData.name || "")
                                            }
                                            Text {
                                                Layout.fillWidth: true
                                                Layout.fillHeight: true
                                                text: tile.modelData.prompt_text || tile.modelData.text || ""
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textSecondary
                                                font.pixelSize: 11
                                                lineHeight: 1.55
                                                wrapMode: Text.WordWrap
                                                maximumLineCount: 2
                                                elide: Text.ElideRight
                                            }
                                        }
                                        TapHandler {
                                            acceptedButtons: Qt.LeftButton
                                            onDoubleTapped: controller.editCard(tile.modelData.id)
                                        }
                                        HoverHandler { id: bodyHover }
                                        ToolTip.visible: bodyHover.hovered
                                        ToolTip.text: window.tr("reference.double_click")
                                    }
                                    // 页脚（.rf-foot）：等宽元信息 + 橙色「使用并返回」文字链接
                                    Item {
                                        Layout.fillWidth: true
                                        implicitHeight: 18
                                        visible: !tile.expanded
                                        Text {
                                            anchors.left: parent.left
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: window.cardMeta(tile.modelData)
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textDisabled
                                            font.pixelSize: 11
                                            font.family: "Consolas"
                                            elide: Text.ElideRight
                                        }
                                        Text {
                                            objectName: "referenceUseCard"
                                            anchors.right: parent.right
                                            anchors.verticalCenter: parent.verticalCenter
                                            visible: !tile.dimmed
                                            text: window.tr("reference.use_return")
                                            textFormat: Text.PlainText
                                            color: useHover.hovered ? Shell.theme.accentPressed : Shell.theme.accent
                                            font.pixelSize: 11
                                            font.weight: Font.DemiBold
                                            HoverHandler { id: useHover }
                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: controller.useCard(tile.modelData.id)
                                            }
                                        }
                                    }
                                    // 试听展开态（设计外状态）：页脚换成播放条，不改变卡片高度
                                    RowLayout {
                                        Layout.fillWidth: true
                                        implicitHeight: 18
                                        visible: tile.expanded
                                        spacing: 8
                                        Item {
                                            width: 18
                                            height: 18
                                            Text {
                                                anchors.centerIn: parent
                                                text: tile.previewPlayer && tile.previewPlayer.playing ? "Ⅱ" : "▶"
                                                color: Shell.theme.accentText
                                                font.pixelSize: 11
                                            }
                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                enabled: tile.previewPlayer && tile.previewPlayer.ready
                                                onClicked: tile.previewPlayer.toggle()
                                            }
                                        }
                                        Slider {
                                            Layout.fillWidth: true
                                            implicitHeight: 16
                                            from: 0; to: 1
                                            enabled: tile.previewPlayer && tile.previewPlayer.ready
                                            value: tile.previewPlayer ? tile.previewPlayer.positionRatio : 0
                                            onMoved: tile.previewPlayer.seekRatio(value)
                                        }
                                        Text {
                                            text: window.secondsLabel(tile.modelData.duration_seconds)
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textDisabled
                                            font.pixelSize: 11
                                            font.family: "Consolas"
                                        }
                                    }
                                }
                            }
                        }
                    }
                    // 底栏提示（.rf-wf 的左侧 note）
                    Text {
                        Layout.fillWidth: true
                        visible: controller.cards.length > 0
                        text: window.libraryNote()
                        textFormat: Text.PlainText
                        color: Shell.theme.textDisabled
                        font.pixelSize: 12
                        elide: Text.ElideRight
                    }
                }
            }

            // 编辑卡片（.rf-edit）
            Item {
                ScrollView {
                    id: editorScroll
                    anchors.fill: parent
                    anchors.leftMargin: 18
                    anchors.rightMargin: 18
                    anchors.topMargin: 16
                    anchors.bottomMargin: 12
                    clip: true
                    contentWidth: availableWidth
                    ScrollBar.vertical: VScrollBar { }
                    Item {
                        id: editorStage
                        width: editorScroll.availableWidth
                        // 宽窗撑满视口（右列 textarea 才能吃掉剩余高度）；窄窗取内容高度可滚
                        height: Math.max(editorScroll.availableHeight, editorGrid.implicitHeight)
                        GridLayout {
                            id: editorGrid
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: parent.top
                            height: parent.height
                            columns: window.wideEditor ? 2 : 1
                            columnSpacing: 18
                            rowSpacing: 14
                            // 左列 404：名称 / 参考音频 / 参考语言 / 识别文本说明
                            ColumnLayout {
                                Layout.preferredWidth: window.wideEditor ? 404 : -1
                                Layout.maximumWidth: window.wideEditor ? 404 : 100000
                                Layout.fillWidth: !window.wideEditor
                                Layout.fillHeight: window.wideEditor
                                Layout.alignment: Qt.AlignTop
                                spacing: 14
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    RLabel { text: window.tr("flow.infer.card_name") }
                                    RField {
                                        objectName: "referenceName"
                                        Layout.fillWidth: true
                                        enabled: !controller.busy && !controller.locked
                                        Binding on text { value: controller.name; restoreMode: Binding.RestoreNone }
                                        onTextEdited: controller.name = text
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    RLabel { text: window.tr("reference.audio") }
                                    Rectangle {
                                        id: audioDrop
                                        Layout.fillWidth: true
                                        implicitHeight: audioDropRow.implicitHeight + 32
                                        radius: 9
                                        color: Shell.theme.surfaceAlt
                                        // 稿 .rf-drop 是虚线投放区：用 ShapePath.DashLine 画 1px 虚线框
                                        Shape {
                                            anchors.fill: parent
                                            ShapePath {
                                                strokeColor: dropArea.containsDrag ? Shell.theme.accent : Shell.theme.borderStrong
                                                strokeWidth: 1
                                                fillColor: "transparent"
                                                strokeStyle: ShapePath.DashLine
                                                dashPattern: [4, 3]
                                                startX: 0
                                                startY: 0
                                                PathLine { x: audioDrop.width; y: 0 }
                                                PathLine { x: audioDrop.width; y: audioDrop.height }
                                                PathLine { x: 0; y: audioDrop.height }
                                                PathLine { x: 0; y: 0 }
                                            }
                                        }
                                        ColumnLayout {
                                            id: audioDropRow
                                            anchors.centerIn: parent
                                            width: Math.max(0, parent.width - 32)
                                            spacing: 7
                                            Text {
                                                Layout.alignment: Qt.AlignHCenter
                                                text: window.tr("reference.drop_audio")
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textSecondary
                                                font.pixelSize: 12
                                            }
                                            Text {
                                                Layout.alignment: Qt.AlignHCenter
                                                Layout.maximumWidth: audioDrop.width - 32
                                                visible: controller.audioPath !== ""
                                                text: controller.audioPath + (window.audioDurationLabel() !== ""
                                                      ? " · " + window.audioDurationLabel() : "")
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textDisabled
                                                font.pixelSize: 11
                                                elide: Text.ElideMiddle
                                                HoverHandler { id: pathHover }
                                                ToolTip.visible: pathHover.hovered
                                                ToolTip.text: controller.audioPath
                                            }
                                            RButton {
                                                objectName: "referenceChooseAudio"
                                                Layout.alignment: Qt.AlignHCenter
                                                label: window.tr(controller.audioPath === "" ? "reference.choose_audio" : "reference.change_audio")
                                                enabled: !controller.busy && !controller.locked
                                                onActivated: audioDialog.open()
                                            }
                                        }
                                        DropArea {
                                            id: dropArea
                                            anchors.fill: parent
                                            enabled: !controller.busy && !controller.locked
                                            keys: ["text/uri-list"]
                                            onDropped: function (drop) {
                                                if (!drop.hasUrls || drop.urls.length !== 1) { drop.accepted = false; return }
                                                controller.chooseAudio(drop.urls[0].toString()); drop.acceptProposedAction()
                                            }
                                        }
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    RLabel { text: window.tr("reference.language") }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 8
                                        FxComboBox {
                                            objectName: "referenceLanguage"
                                            Layout.fillWidth: true
                                            implicitHeight: 32
                                            enabled: !controller.busy && !controller.locked && !controller.asrBusy
                                            model: window.languageLabels
                                            currentIndex: Math.max(0, window.languageCodes.indexOf(controller.language))
                                            label: controller.language === "" ? window.tr("reference.language")
                                                                              : window.langCode(controller.language)
                                            onActivated: controller.language = window.languageCodes[index]
                                        }
                                        RButton {
                                            objectName: "referenceAudition"
                                            label: window.tr("reference.audition")
                                            enabled: controller.audioPath !== "" && controller.player
                                                     && controller.player.ready && !controller.asrBusy
                                            onActivated: controller.player.toggle()
                                        }
                                    }
                                }
                                RBox {
                                    AsrRecognitionControls {
                                        actionName: "referenceAsrStart"
                                        actionLabel: window.tr("reference.asr.recognize")
                                        settings: Object.assign({}, controller.asrSettings,
                                                                {language: window.langCode(controller.language)})
                                        languageVisible: false
                                        settingsReady: !!controller.asrOptions.models
                                        canStart: controller.asrReady
                                        running: controller.asrBusy
                                        progress: controller.asrProgress
                                        statusText: controller.asrHasError ? "" : controller.asrStatus
                                        errorText: controller.asrHasError
                                                   ? (controller.asrDetail || controller.asrStatus) : ""
                                        onEdited: function(value) { controller.setAsrSettings(value) }
                                        onStartRequested: function(value) { controller.startAsr(value) }
                                        onCancelRequested: controller.cancelAsr()
                                    }
                                    RNote { text: window.tr("reference.asr.temporary") }
                                }
                                Item { Layout.fillHeight: true; visible: window.wideEditor }
                            }
                            // 右列 fill：参考文本（吃掉上部可用高度）+ 识别候选/占位卡
                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                Layout.alignment: Qt.AlignTop
                                spacing: 14
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    spacing: 6
                                    RLabel { text: window.tr("flow.infer.card_text") }
                                    TextArea {
                                        objectName: "referenceText"
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true
                                        Layout.minimumHeight: 180
                                        enabled: !controller.busy && !controller.locked
                                        wrapMode: TextArea.WordWrap
                                        topPadding: 10
                                        bottomPadding: 10
                                        leftPadding: 10
                                        rightPadding: 10
                                        color: Shell.theme.text
                                        font.pixelSize: 12
                                        selectByMouse: true
                                        text: controller.text
                                        background: Rectangle {
                                            radius: 8
                                            color: Shell.theme.surface
                                            border.width: 1
                                            border.color: activeFocus ? Shell.theme.accent : Shell.theme.borderStrong
                                        }
                                        onTextChanged: if (activeFocus) controller.text = text
                                    }
                                }
                                // 识别候选卡（稿右栏 .rf-box）：固定 160，候选就绪时填内容
                                Item {
                                    objectName: "referenceCandidateSlot"
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 160
                                    // 就绪：候选文本 + 保留原文 / 使用识别文本 + 脚注
                                    Rectangle {
                                        anchors.fill: parent
                                        radius: 9
                                        color: Shell.theme.surfaceAlt
                                        border.width: 1
                                        border.color: Shell.theme.border
                                        visible: controller.asrCandidate !== ""
                                        ColumnLayout {
                                            anchors.fill: parent
                                            anchors.margins: 11
                                            spacing: 8
                                            Text {
                                                Layout.fillWidth: true
                                                text: window.tr("reference.asr.candidate")
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textSecondary
                                                font.pixelSize: 11
                                                wrapMode: Text.WordWrap
                                            }
                                            Rectangle {
                                                Layout.fillWidth: true
                                                Layout.fillHeight: true
                                                implicitHeight: 44
                                                radius: 8
                                                color: Shell.theme.surface
                                                border.width: 1
                                                border.color: Shell.theme.border
                                                TextArea {
                                                    id: candidateText
                                                    objectName: "referenceAsrCandidate"
                                                    anchors.fill: parent
                                                    anchors.margins: 10
                                                    readOnly: true
                                                    wrapMode: TextArea.WordWrap
                                                    text: controller.asrCandidate
                                                    color: Shell.theme.text
                                                    font.pixelSize: 12
                                                    background: null
                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 8
                                                RButton {
                                                    objectName: "referenceAsrKeep"
                                                    label: window.tr("reference.asr.keep")
                                                    enabled: !controller.asrBusy && !controller.busy && !controller.locked
                                                    onActivated: controller.keepAsrOriginal()
                                                }
                                                RButton {
                                                    objectName: "referenceAsrUse"
                                                    primary: true
                                                    label: window.tr("reference.asr.use")
                                                    enabled: !controller.asrBusy && !controller.busy && !controller.locked
                                                    onActivated: controller.useAsrCandidate()
                                                }
                                                Item { Layout.fillWidth: true }
                                            }
                                            Text {
                                                Layout.fillWidth: true
                                                text: window.tr("reference.asr.candidate_hint")
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textDisabled
                                                font.pixelSize: 12
                                                wrapMode: Text.WordWrap
                                                elide: Text.ElideRight
                                                maximumLineCount: 1
                                            }
                                        }
                                    }
                                    // 未就绪：低调占位卡（不留白），说明「可手动填写后保存」
                                    Rectangle {
                                        anchors.fill: parent
                                        radius: 9
                                        color: Shell.theme.surfaceAlt
                                        border.width: 1
                                        border.color: Shell.theme.border
                                        visible: controller.asrCandidate === ""
                                        ColumnLayout {
                                            anchors.centerIn: parent
                                            width: Math.max(0, parent.width - 40)
                                            spacing: 7
                                            Rectangle {
                                                Layout.alignment: Qt.AlignHCenter
                                                width: 28
                                                height: 28
                                                radius: 14
                                                color: "transparent"
                                                border.width: 1
                                                border.color: Shell.theme.borderStrong
                                                Text {
                                                    anchors.centerIn: parent
                                                    text: "…"
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 12
                                                }
                                            }
                                            Text {
                                                objectName: "referenceCandidatePlaceholder"
                                                Layout.fillWidth: true
                                                horizontalAlignment: Text.AlignHCenter
                                                text: controller.asrBusy ? controller.asrStatus
                                                      : (controller.asrHasError ? window.tr("reference.asr.unavailable")
                                                                                : window.tr("reference.asr.available"))
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textSecondary
                                                font.pixelSize: 12
                                                wrapMode: Text.WordWrap
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        // 底栏（.rf-wf）：分隔线 + 左脏提示 + 右「放弃修改 / 保存」
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 60
            visible: controller.editor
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
                anchors.leftMargin: 18
                anchors.rightMargin: 18
                anchors.topMargin: 14
                anchors.bottomMargin: 14
                spacing: 8
                Text {
                    Layout.fillWidth: true
                    text: controller.audioWarning ? window.tr("reference.audio_changed")
                          : (controller.status !== "" ? controller.status : "")
                    textFormat: Text.PlainText
                    color: controller.audioWarning ? Shell.theme.warning : Shell.theme.textDisabled
                    font.pixelSize: 11
                    elide: Text.ElideRight
                }
                RButton {
                    objectName: "referenceDiscard"
                    implicitHeight: 32
                    label: window.tr("reference.discard")
                    enabled: !controller.busy
                    onActivated: controller.resolveNavigation("discard")
                }
                RButton {
                    objectName: "referenceSave"
                    implicitHeight: 32
                    primary: true
                    label: controller.busy ? window.tr("reference.saving") : window.tr("common.save")
                    enabled: controller.canSave
                    onActivated: controller.save()
                }
            }
        }
    }

    Popup {
        visible: controller.confirmVisible
        anchors.centerIn: Overlay.overlay
        width: Math.min(window.width - 40, 460)
        modal: true
        closePolicy: Popup.NoAutoClose
        contentItem: ColumnLayout {
            Text { Layout.fillWidth: true; text: window.tr("reference.unsaved"); wrapMode: Text.WordWrap; color: Shell.theme.text }
            RowLayout {
                FxButton { label: window.tr("common.save"); enabled: controller.canSave; onActivated: controller.resolveNavigation("save") }
                FxButton { label: window.tr("reference.discard"); onActivated: controller.resolveNavigation("discard") }
                FxButton { label: window.tr("common.cancel"); onActivated: controller.resolveNavigation("cancel") }
            }
        }
    }
    Popup {
        visible: controller.deleteConfirmVisible
        anchors.centerIn: Overlay.overlay
        width: Math.min(window.width - 40, 460)
        modal: true
        closePolicy: Popup.NoAutoClose
        contentItem: ColumnLayout {
            Text { Layout.fillWidth: true; text: window.tr("reference.delete_confirm"); wrapMode: Text.WordWrap; color: Shell.theme.text }
            RowLayout {
                FxButton { label: window.tr("reference.delete"); onActivated: controller.confirmRemove(true) }
                FxButton { label: window.tr("common.cancel"); onActivated: controller.confirmRemove(false) }
            }
        }
    }
}
