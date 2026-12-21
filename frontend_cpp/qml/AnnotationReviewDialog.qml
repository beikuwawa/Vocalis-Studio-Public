// Revision editor; all text edits stay in its controller until explicit save.
//
// UI v2（整窗三栏编辑器）：页头（标题 + 关闭）/ 左栏（搜索 + 筛选 + 行卡）/
// 中栏（原音频、详情、波形、播放、上一条/下一条）/ 右栏（文本编辑 + 已校对勾选）/
// 底部动作条（分隔线 + 关闭 / 另存为 .list / 保存新版本，主操作最右）。
// 只重排现有控件，不新增字段、不改 controller 绑定与 IPC。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts
import Vocalis 1.0

Popup {
    id: dialog
    objectName: "annotationReviewDialog"
    required property var controller
    parent: Overlay.overlay
    anchors.centerIn: parent
    // 模态家族尺寸
    readonly property real fitWidth: (parent ? parent.width : 1488) - 64
    readonly property real fitHeight: (parent ? parent.height : 948) - 64
    width: Math.min(1280, fitWidth)
    height: Math.min(840, fitHeight)
    padding: 0
    modal: true
    dim: true
    focus: true
    closePolicy: Popup.NoAutoClose
    Overlay.modal: Rectangle { color: Qt.rgba(48 / 255, 44 / 255, 40 / 255, 0.28) }
    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    // 56 规范空态：虚线框 + 主文案 + 说明。三栏共用一份，避免再出现无标签灰块
    component DashedEmpty: Item {
        id: emptyFrame
        property string title
        property string detail
        property color strokeColor: Shell.theme.borderStrong
        Rectangle {
            anchors.fill: parent
            radius: 10
            color: Shell.theme.surface
        }
        Canvas {
            anchors.fill: parent
            onPaint: {
                const ctx = getContext("2d")
                ctx.clearRect(0, 0, width, height)
                ctx.strokeStyle = emptyFrame.strokeColor
                ctx.lineWidth = 1
                if (ctx.setLineDash) ctx.setLineDash([5, 4])
                const r = 10
                ctx.beginPath()
                ctx.moveTo(r + 0.5, 0.5)
                ctx.lineTo(width - r - 0.5, 0.5)
                ctx.quadraticCurveTo(width - 0.5, 0.5, width - 0.5, r + 0.5)
                ctx.lineTo(width - 0.5, height - r - 0.5)
                ctx.quadraticCurveTo(width - 0.5, height - 0.5, width - r - 0.5, height - 0.5)
                ctx.lineTo(r + 0.5, height - 0.5)
                ctx.quadraticCurveTo(0.5, height - 0.5, 0.5, height - r - 0.5)
                ctx.lineTo(0.5, r + 0.5)
                ctx.quadraticCurveTo(0.5, 0.5, r + 0.5, 0.5)
                ctx.stroke()
            }
            onWidthChanged: requestPaint()
            onHeightChanged: requestPaint()
        }
        ColumnLayout {
            anchors.centerIn: parent
            width: Math.max(0, emptyFrame.width - 48)
            spacing: 6
            Text {
                Layout.fillWidth: true
                text: emptyFrame.title
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
            }
            Text {
                Layout.fillWidth: true
                visible: emptyFrame.detail !== ""
                text: emptyFrame.detail
                textFormat: Text.PlainText
                color: Shell.theme.textDisabled
                font.pixelSize: Shell.theme.fontMicro
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
            }
        }
    }

    // 直接实例化（走查/截图）时 controller 可能不是标注编辑器，这里只做取值守卫
    readonly property bool hasSelection: dialog.controller && dialog.controller.selected >= 0
    // 音频区控件只在真实播放器存在时取状态（直接实例化走查时 controller 可能不是编辑器）
    readonly property bool playerReady: !!(dialog.controller.player && dialog.controller.player.ready)
    readonly property bool playerPlaying: !!(dialog.controller.player && dialog.controller.player.playing)
    readonly property string statusLine: {
        const error = dialog.controller.errorText
        if (error) return error
        return dialog.controller.statusText || ""
    }
    readonly property string filterLabel: {
        const labels = dialog.controller.filterLabels
        const index = dialog.controller.filterIndex
        return (labels && index >= 0 && index < labels.length) ? labels[index] : ""
    }

    // 模态规范：遮罩 + 投影 + 圆角 + 细边。投影画在面层之下
    background: Item {
        Rectangle {
            anchors.fill: parent
            anchors.leftMargin: -14
            anchors.rightMargin: -14
            anchors.topMargin: 6
            anchors.bottomMargin: -22
            radius: Shell.theme.radiusLg + 12
            color: Shell.theme.shadowColor
            opacity: 0.20
        }
        Rectangle {
            anchors.fill: parent
            radius: Shell.theme.radiusLg
            color: Shell.theme.surface
            border.width: 1
            border.color: Shell.theme.border
        }
    }

    FileDialog {
        id: exportDialog
        title: dialog.tr("annotation.editor.export_title")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "list"
        nameFilters: [dialog.tr("annotation.editor.list_filter")]
        onAccepted: dialog.controller.exportList(selectedFile)
    }
    Popup {
        id: closePrompt
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(430, (parent ? parent.width : 462) - 32)
        modal: true; dim: true; focus: true; padding: 17
        visible: dialog.visible && dialog.controller.closeConfirm
        closePolicy: Popup.NoAutoClose
        Overlay.modal: Rectangle { color: Qt.rgba(48 / 255, 44 / 255, 40 / 255, 0.28) }
        onOpened: continueButton.forceActiveFocus()
        background: Rectangle { color: Shell.theme.surface; radius: Shell.theme.radiusLg; border.width: 1; border.color: Shell.theme.border }
        contentItem: ColumnLayout {
            spacing: 11
            Keys.onEscapePressed: dialog.controller.continueEditing()
            Text { Layout.fillWidth: true; text: dialog.tr("annotation.editor.unsaved_title"); textFormat: Text.PlainText; font.pixelSize: 13; font.weight: Font.DemiBold; color: Shell.theme.text; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: dialog.tr("annotation.editor.unsaved_body"); textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: 12; lineHeight: 1.65; wrapMode: Text.Wrap }
            RowLayout {
                Layout.fillWidth: true
                spacing: 7
                Item { Layout.fillWidth: true }
                FxButton { Layout.preferredHeight: 29; label: dialog.tr("annotation.editor.continue"); onActivated: dialog.controller.continueEditing() }
                FxButton { Layout.preferredHeight: 29; label: dialog.tr("annotation.editor.discard"); onActivated: dialog.controller.discardClose() }
                PrimaryButton { id: continueButton; Layout.preferredHeight: 29; label: dialog.tr("annotation.editor.save"); onActivated: dialog.controller.saveAndClose() }
            }
        }
    }
    Popup {
        id: partialPrompt
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(430, (parent ? parent.width : 462) - 32)
        modal: true; dim: true; focus: true; padding: 17
        visible: dialog.visible && dialog.controller.partialConfirm
        closePolicy: Popup.NoAutoClose
        Overlay.modal: Rectangle { color: Qt.rgba(48 / 255, 44 / 255, 40 / 255, 0.28) }
        onOpened: partialNo.forceActiveFocus()
        background: Rectangle { color: Shell.theme.surface; radius: Shell.theme.radiusLg; border.width: 1; border.color: Shell.theme.border }
        contentItem: ColumnLayout {
            spacing: 11
            Keys.onEscapePressed: dialog.controller.cancelPartial()
            Text { Layout.fillWidth: true; text: dialog.tr("annotation.editor.partial_title"); textFormat: Text.PlainText; font.pixelSize: 13; font.weight: Font.DemiBold; color: Shell.theme.text; wrapMode: Text.Wrap }
            Text { Layout.fillWidth: true; text: dialog.controller.partialText; textFormat: Text.PlainText; color: Shell.theme.textSecondary; font.pixelSize: 12; lineHeight: 1.65; wrapMode: Text.Wrap }
            RowLayout {
                Layout.fillWidth: true
                spacing: 7
                Item { Layout.fillWidth: true }
                FxButton { id: partialNo; Layout.preferredHeight: 29; label: dialog.tr("annotation.editor.no"); onActivated: dialog.controller.cancelPartial() }
                PrimaryButton { Layout.preferredHeight: 29; label: dialog.tr("annotation.editor.partial_yes"); onActivated: dialog.controller.confirmPartial() }
            }
        }
    }

    contentItem: ColumnLayout {
        spacing: 0
        Keys.onEscapePressed: dialog.controller.requestClose()

        // 页头（模态家族）：标题 + 说明；关闭只在底栏一个入口
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 0
            RowLayout {
                Layout.fillWidth: true
                Layout.leftMargin: 22
                Layout.rightMargin: 22
                Layout.topMargin: 18
                Layout.bottomMargin: 10
                spacing: 12
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 3
                    Text {
                        Layout.fillWidth: true
                        text: dialog.tr("annotation.editor.open")
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: 20
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: text !== ""
                        text: dialog.controller.headerText || ""
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                    }
                }
            }
        }

        // 三栏主体
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.leftMargin: 22
            Layout.rightMargin: 22
            Layout.topMargin: 4
            Layout.bottomMargin: 14
            spacing: 14

            // 左栏：搜索 + 筛选 + 行列表
            Rectangle {
                Layout.preferredWidth: Math.max(250, Math.min(340, dialog.width * 0.24))
                Layout.fillHeight: true
                radius: Shell.theme.radiusLg
                color: Shell.theme.surface
                border.width: 1
                border.color: Shell.theme.border

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 14
                    spacing: 10
                    FxTextField {
                        id: search
                        Layout.fillWidth: true
                        text: dialog.controller.query
                        placeholderText: dialog.tr("annotation.editor.search")
                        enabled: dialog.controller.loaded && !dialog.controller.editingLocked
                        onTextEdited: dialog.controller.query = text
                    }
                    FxComboBox {
                        objectName: "annotationReviewFilter"
                        Layout.fillWidth: true
                        model: dialog.controller.filterLabels
                        currentIndex: dialog.controller.filterIndex
                        label: dialog.filterLabel !== "" ? dialog.filterLabel
                                                          : dialog.tr("annotation.editor.filter_all")
                        enabled: dialog.controller.loaded && !dialog.controller.editingLocked
                        onActivated: dialog.controller.filterIndex = index
                    }
                    ListView {
                        id: entries
                        objectName: "annotationReviewRows"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: 120
                        model: dialog.controller.rows
                        activeFocusOnTab: true
                        Keys.onUpPressed: dialog.controller.previous()
                        Keys.onDownPressed: dialog.controller.next()
                        currentIndex: dialog.controller.selected
                        clip: true
                        spacing: 2
                        boundsBehavior: Flickable.StopAtBounds
                        ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                        delegate: Rectangle {
                            id: entryRow
                            required property int index
                            required property string nameLabel
                            required property string statusLabel
                            width: entries.width
                            height: 56
                            radius: Shell.theme.radiusMd
                            color: dialog.controller.selected === index
                                   ? Shell.theme.tint
                                   : rowHover.hovered ? Shell.theme.hover : "transparent"
                            activeFocusOnTab: true
                            Accessible.role: Accessible.ListItem
                            Accessible.name: nameLabel
                            HoverHandler { id: rowHover }
                            Rectangle {
                                visible: dialog.controller.selected === entryRow.index
                                anchors.left: parent.left
                                anchors.verticalCenter: parent.verticalCenter
                                width: 3
                                height: parent.height - 16
                                radius: 1.5
                                color: Shell.theme.accent
                            }
                            Column {
                                anchors.fill: parent
                                anchors.leftMargin: 11
                                anchors.rightMargin: 8
                                anchors.topMargin: 8
                                anchors.bottomMargin: 6
                                spacing: 3
                                Text { width: parent.width; text: entryRow.nameLabel; textFormat: Text.PlainText; color: Shell.theme.text; elide: Text.ElideRight; font.pixelSize: 13 }
                                Text { width: parent.width; text: entryRow.statusLabel; textFormat: Text.PlainText; color: Shell.theme.textSecondary; elide: Text.ElideRight; font.pixelSize: Shell.theme.fontMicro }
                            }
                            Keys.onReturnPressed: dialog.controller.selectRow(entryRow.index)
                            MouseArea { anchors.fill: parent; enabled: !dialog.controller.editingLocked; cursorShape: Qt.PointingHandCursor; onClicked: { entries.forceActiveFocus(); dialog.controller.selectRow(entryRow.index) } }
                        }
                        DashedEmpty {
                            anchors.centerIn: parent
                            width: Math.max(120, entries.width - 16)
                            height: Math.min(150, Math.max(96, entries.height - 16))
                            visible: entries.count === 0
                            title: dialog.tr("flow.review.empty")
                            detail: dialog.tr("annotation.editor.empty_row_hint")
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        text: dialog.controller.countsText || ""
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        wrapMode: Text.Wrap
                    }
                }
            }

            // 中栏：原音频 / 详情 / 波形 / 播放 / 上一条·下一条
            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumWidth: 200
                radius: Shell.theme.radiusLg
                color: Shell.theme.surface
                border.width: 1
                border.color: Shell.theme.border

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 10
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 10
                        Text {
                            text: dialog.tr("annotation.editor.source")
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                        }
                        FxTextField {
                            Layout.fillWidth: true
                            text: dialog.controller.selectedPath
                            readOnly: true
                            ToolTip.visible: hovered
                            ToolTip.text: text
                        }
                    }
                    ScrollView {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 92
                        Layout.minimumHeight: 56
                        clip: true
                        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                        ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                        TextArea {
                            text: dialog.controller.selectedDetails
                            textFormat: TextEdit.PlainText
                            readOnly: true
                            selectByMouse: true
                            wrapMode: TextEdit.Wrap
                            font.pixelSize: Shell.theme.fontCaption
                            color: Shell.theme.textSecondary
                            background: Rectangle { color: Shell.theme.surfaceAlt; radius: Shell.theme.radiusMd }
                        }
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: 110
                        color: Shell.theme.surfaceAlt
                        radius: Shell.theme.radiusMd
                        border.width: 1
                        border.color: Shell.theme.border
                        clip: true
                        WaveformItem {
                            anchors.fill: parent
                            peaksPath: dialog.controller.peaksPath
                            peaksSha256: dialog.controller.peaksSha256
                            durationMs: dialog.playerReady ? dialog.controller.player.durationMs : 0
                            waveColor: Shell.theme.accent
                            tickColor: Shell.theme.textSecondary
                            baselineColor: Shell.theme.border
                        }
                        MouseArea {
                            anchors.fill: parent
                            enabled: dialog.playerReady
                            onClicked: function(mouse) { dialog.controller.player.seekRatio(Math.max(0, Math.min(1, mouse.x / width))) }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 10
                        FxButton {
                            label: dialog.playerPlaying ? dialog.tr("annotation.editor.pause") : dialog.tr("annotation.editor.play")
                            enabled: dialog.playerReady
                            onActivated: dialog.controller.player.toggle()
                        }
                        Text {
                            Layout.fillWidth: true
                            text: dialog.controller.playbackText || ""
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                            elide: Text.ElideRight
                        }
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 1
                        color: Shell.theme.border
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        FxButton { label: dialog.tr("annotation.editor.previous"); enabled: dialog.controller.canPrevious; onActivated: dialog.controller.previous() }
                        FxButton { label: dialog.tr("annotation.editor.next"); enabled: dialog.controller.canNext; onActivated: dialog.controller.next() }
                        Item { Layout.fillWidth: true }
                    }
                }
                DashedEmpty {
                    anchors.fill: parent
                    anchors.margins: 16
                    visible: !dialog.hasSelection
                    title: dialog.tr("annotation.editor.empty_audio")
                    detail: dialog.tr("flow.review.empty")
                }
            }

            // 右栏：校对状态 + 文本编辑 + 保存说明
            Rectangle {
                Layout.preferredWidth: Math.max(300, Math.min(420, dialog.width * 0.3))
                Layout.fillHeight: true
                radius: Shell.theme.radiusLg
                color: Shell.theme.surface
                border.width: 1
                border.color: Shell.theme.border

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 10
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Rectangle {
                            visible: dialog.hasSelection
                            Layout.preferredWidth: 7
                            Layout.preferredHeight: 7
                            radius: 3.5
                            color: dialog.controller.selectedReviewed ? Shell.theme.success : Shell.theme.textDisabled
                        }
                        Text {
                            Layout.fillWidth: true
                            visible: dialog.hasSelection
                            text: dialog.controller.selectedReviewed
                                  ? dialog.tr("annotation.editor.reviewed")
                                  : dialog.tr("annotation.editor.unreviewed")
                            textFormat: Text.PlainText
                            color: dialog.controller.selectedReviewed ? Shell.theme.success : Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                            elide: Text.ElideRight
                        }
                        Item { Layout.fillWidth: !dialog.hasSelection }
                        CheckBox {
                            text: dialog.tr("annotation.editor.reviewed_check")
                            checked: dialog.controller.selectedReviewed
                            enabled: dialog.controller.canReview
                            onToggled: dialog.controller.setReviewed(checked)
                        }
                    }
                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: 160
                        ScrollView {
                            id: textViewport
                            anchors.fill: parent
                            clip: true
                            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                            ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                            TextArea {
                                objectName: "annotationReviewText"
                                text: dialog.controller.selectedText
                                textFormat: TextEdit.PlainText
                                readOnly: !dialog.controller.selectedEditable
                                selectByMouse: true
                                wrapMode: TextEdit.Wrap
                                placeholderText: dialog.hasSelection ? dialog.tr("annotation.editor.text_placeholder") : ""
                                font.pixelSize: Shell.theme.fontBody
                                color: Shell.theme.text
                                onTextChanged: { if (activeFocus && !readOnly) dialog.controller.setSelectedText(text) }
                                background: Rectangle { color: Shell.theme.surface; radius: Shell.theme.radiusMd; border.width: 1; border.color: Shell.theme.border }
                            }
                        }
                        Text {
                            anchors.centerIn: parent
                            width: Math.max(0, parent.width - 48)
                            visible: false
                            text: dialog.tr("annotation.editor.text_placeholder")
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.Wrap
                        }
                        DashedEmpty {
                            anchors.centerIn: parent
                            width: Math.max(120, parent.width - 24)
                            height: Math.max(120, parent.height - 16)
                            visible: !dialog.hasSelection
                            title: dialog.tr("annotation.editor.text_placeholder")
                            detail: dialog.tr("annotation.editor.save_hint")
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        text: dialog.tr("annotation.editor.save_hint")
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        wrapMode: Text.Wrap
                    }
                }
            }
        }

        // ── 底部动作条（模态家族）：状态 + 关闭 / 另存为 .list / 保存新版本（主操作最右）──
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 22
            Layout.rightMargin: 22
            Layout.topMargin: 6
            Layout.bottomMargin: 16
            spacing: 7
            Text {
                Layout.fillWidth: true
                text: dialog.statusLine
                textFormat: Text.PlainText
                color: dialog.controller.errorText ? Shell.theme.failure : Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                elide: Text.ElideRight
            }
            FxButton {
                Layout.preferredHeight: 29
                label: dialog.tr("annotation.editor.close")
                enabled: !dialog.controller.busy
                onActivated: dialog.controller.requestClose()
            }
            FxButton {
                Layout.preferredHeight: 29
                label: dialog.tr("annotation.editor.export")
                enabled: dialog.controller.canExport
                onActivated: exportDialog.open()
            }
            PrimaryButton {
                objectName: "annotationReviewSave"
                Layout.preferredHeight: 29
                label: dialog.tr("annotation.editor.save")
                enabled: dialog.controller.canSave
                onActivated: dialog.controller.requestSave()
            }
        }
    }
}
