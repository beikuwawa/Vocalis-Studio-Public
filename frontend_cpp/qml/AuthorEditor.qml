// 作者窗口（64-author 稿）单页两栏布局。
//
// 左栏：作品资料 / 展示信息 / 链接 / 选择封面 / 作品样音 / 选择 bank 文件（+ 关联作品）；
// 右栏：作品预览卡 + 兼容检查 + 检查结果，一屏看全，不再用三步页签。
// 底部动作：保存资料｜保存并继续｜导出适配包（主）。
//
// 业务语义不变：表单权威在客户端；保存/草稿仍走 author.* op；表单控件**非绑定**，
// C++ 发 formLoaded() 后命令式回填，用户键入经 onTextEdited 上行。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
// qmllint disable import
// Qt 6.7.3 的 qmltypes 把 FileDialog 同时登记在 QtQuick.Dialogs 与 QtQuick.Controls。
import QtQuick.Dialogs
// qmllint enable import
import Vocalis 1.0

Item {
    id: editor
    objectName: "authorEditor"

    // 文件选择器的挂起目标（选完回调落回对应行/关联行）。
    property int pendingSampleRow: -1
    property int pendingRelatedRow: -1
    property int optionRevision: 0

    readonly property string selectedTagsText: {
        const revision = optionRevision
        let labels = []
        for (let row = 0; row < tagProjection.count; ++row) {
            const item = tagProjection.itemAt(row)
            if (item && item.selected) labels.push(item.label)
        }
        return labels.join("、")
    }
    readonly property string selectedLanguagesText: {
        const revision = optionRevision
        let labels = []
        for (let row = 0; row < languageProjection.count; ++row) {
            const item = languageProjection.itemAt(row)
            if (item && item.selected) labels.push(item.label)
        }
        return labels.join("、")
    }
    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    FileDialog {
        id: coverDialog
        title: editor.tr("author.pick_cover")
        nameFilters: [editor.tr("author.filter_image")]
        onAccepted: Shell.author.chooseCover(selectedFile)
    }
    FileDialog {
        id: sampleDialog
        title: editor.tr("author.pick_sample")
        nameFilters: [editor.tr("author.filter_audio")]
        onAccepted: Shell.author.chooseSample(editor.pendingSampleRow, selectedFile)
    }
    FileDialog {
        id: avatarDialog
        title: editor.tr("author.pick_avatar")
        nameFilters: [editor.tr("author.filter_image")]
        onAccepted: Shell.author.chooseRelatedAvatar(editor.pendingRelatedRow, selectedFile)
    }
    FileDialog {
        id: relatedSampleDialog
        title: editor.tr("author.pick_sample")
        nameFilters: [editor.tr("author.filter_audio")]
        onAccepted: Shell.author.chooseRelatedSample(editor.pendingRelatedRow, editor.pendingSampleRow, selectedFile)
    }
    FileDialog {
        id: bankDialog
        title: editor.tr("author.pick_bank")
        nameFilters: [editor.tr("author.filter_bank")]
        fileMode: FileDialog.OpenFiles
        onAccepted: Shell.author.addBankFiles(selectedFiles)
    }
    FileDialog {
        id: outputFileDialog
        title: editor.tr("author.pick_output")
        nameFilters: [editor.tr("author.filter_bank")]
        onAccepted: Shell.author.chooseOutputFile(selectedFile)
    }
    FolderDialog {
        id: outputFolderDialog
        title: editor.tr("author.pick_output")
        onAccepted: Shell.author.chooseOutputFolder(selectedFolder)
    }

    // 选中标签 / 语言投影：模块标签输入框与预览卡标签共用同一份模型
    Repeater {
        id: tagProjection
        model: Shell.author.tagOptions
        delegate: Item {
            required property string label
            required property bool selected
            visible: false
            onLabelChanged: ++editor.optionRevision
            onSelectedChanged: ++editor.optionRevision
        }
    }
    Repeater {
        id: languageProjection
        model: Shell.author.languageOptions
        delegate: Item {
            required property string label
            required property bool selected
            visible: false
            onLabelChanged: ++editor.optionRevision
            onSelectedChanged: ++editor.optionRevision
        }
    }

    // ---- 小组件（零 JS：状态全部来自 Shell.author）----
    component FieldLabel: Text {
        color: Shell.theme.textDisabled
        font.pixelSize: 10
        font.weight: Font.Normal
        textFormat: Text.PlainText
    }

    component AuthorLine: FxTextField {
        id: lineField
        property int fieldId
        implicitHeight: 30
        leftPadding: 9
        rightPadding: 9
        font.pixelSize: 11
        placeholderTextColor: Shell.theme.textDisabled
        background: Rectangle {
            radius: 6
            color: Shell.theme.surface
            border.width: 1
            border.color: lineField.activeFocus ? Shell.theme.accent : Shell.theme.borderStrong
        }
        onTextEdited: Shell.author.setField(fieldId, text)
    }

    component AuthorArea: TextArea {
        id: areaField
        property int fieldId
        implicitHeight: 56
        leftPadding: 9
        rightPadding: 9
        topPadding: 6
        bottomPadding: 6
        font.pixelSize: 11
        color: Shell.theme.text
        placeholderTextColor: Shell.theme.textDisabled
        wrapMode: TextArea.Wrap
        background: Rectangle {
            radius: 6
            color: Shell.theme.surface
            border.width: 1
            border.color: areaField.activeFocus ? Shell.theme.accent : Shell.theme.borderStrong
        }
        onTextChanged: if (activeFocus) Shell.author.setField(fieldId, text)
    }

    component AuthorChip: Rectangle {
        id: chip
        property string text
        property bool active
        signal toggled()
        implicitWidth: chipText.implicitWidth + 18
        height: 24
        radius: Shell.theme.radiusPill
        color: active ? Shell.theme.tint : Shell.theme.surface
        border.width: 1
        border.color: active ? Qt.tint("#ffffff", Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g, Shell.theme.accent.b, 0.30))
                             : Shell.theme.borderStrong
        opacity: enabled ? 1 : 0.45
        Text {
            id: chipText
            anchors.centerIn: parent
            text: chip.text
            textFormat: Text.PlainText
            color: chip.active ? Shell.theme.accentText : Shell.theme.textSecondary
            font.pixelSize: 11
            font.weight: chip.active ? Font.DemiBold : Font.Normal
        }
        TapHandler { onTapped: chip.toggled() }
    }

    component AuthorCheckRow: Item {
        id: checkRow
        property string text
        property bool checked
        signal toggled()
        implicitHeight: 20
        implicitWidth: label.implicitWidth + 23
        Rectangle {
            id: box
            anchors.verticalCenter: parent.verticalCenter
            width: 15
            height: 15
            radius: 4
            color: checkRow.checked ? Shell.theme.accent : Shell.theme.surface
            border.width: 1
            border.color: checkRow.checked ? Shell.theme.accent : Shell.theme.borderStrong
            Text {
                anchors.centerIn: parent
                text: "✓"
                visible: checkRow.checked
                color: Shell.theme.onAccent
                font.pixelSize: 9
                font.weight: Font.Bold
            }
        }
        Text {
            id: label
            anchors.left: box.right
            anchors.leftMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            text: checkRow.text
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.pixelSize: 11
        }
        TapHandler { onTapped: checkRow.toggled() }
    }

    // 分组卡
    component AuthorGroup: Rectangle {
        id: groupFrame
        property string title
        property string meta: ""
        default property alias content: groupBody.data
        Layout.fillWidth: true
        implicitHeight: 32 + 11 + groupBody.implicitHeight + 11
        clip: true
        radius: 10
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border
        Rectangle {
            width: parent.width
            height: 32
            color: Shell.theme.surfaceAlt
            Text {
                x: 12
                anchors.verticalCenter: parent.verticalCenter
                text: groupFrame.title
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: 11
                font.weight: Font.DemiBold
            }
            Text {
                anchors.right: parent.right
                anchors.rightMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                text: groupFrame.meta
                visible: text !== ""
                textFormat: Text.PlainText
                color: Shell.theme.textDisabled
                font.pixelSize: 11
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
            id: groupBody
            x: 12
            y: 43
            width: parent.width - 24
            spacing: 10
        }
    }

    component FieldColumn: ColumnLayout {
        spacing: 5
        Layout.fillWidth: true
        // 等分列：GridLayout/RowLayout 里按 1:1(:1) 平分，不被输入框内容宽度带偏
        Layout.preferredWidth: 1
    }

    component SampleRow: Item {
        id: sampleRow
        property string name
        property string source
        property bool selected
        property bool saved
        signal pick()
        signal play()
        signal drop()
        implicitHeight: 30
        Layout.fillWidth: true
        Rectangle {
            anchors.fill: parent
            radius: 7
            color: Shell.theme.surface
            border.width: 1
            border.color: Shell.theme.border
        }
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 9
            anchors.rightMargin: 5
            spacing: 8
            Text {
                text: sampleRow.name
                color: Shell.theme.textDisabled
                font.pixelSize: 9
                font.family: "Cascadia Mono, Consolas"
                Layout.preferredWidth: 44
            }
            Text {
                text: sampleRow.source
                color: Shell.theme.textSecondary
                font.pixelSize: 11
                font.family: "Cascadia Mono, Consolas"
                elide: Text.ElideMiddle
                Layout.fillWidth: true
            }
            Text {
                text: sampleRow.saved ? editor.tr("author.sample_saved") : ""
                visible: sampleRow.saved
                color: Shell.theme.textDisabled
                font.pixelSize: 9
            }
            FxButton {
                Layout.preferredHeight: 24
                compact: true
                label: editor.tr("author.sample_pick")
                onActivated: sampleRow.pick()
            }
            FxButton {
                Layout.preferredHeight: 24
                compact: true
                label: editor.tr("author.sample_play")
                enabled: sampleRow.source !== ""
                onActivated: sampleRow.play()
            }
            FxButton {
                Layout.preferredHeight: 24
                compact: true
                label: editor.tr("author.sample_drop")
                enabled: sampleRow.selected
                onActivated: sampleRow.drop()
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // 页头：标题 / 副标题 / 应用个人资料 / 关闭
        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: 48
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 16
                anchors.rightMargin: 16
                spacing: 10
                Text {
                    text: editor.tr("author.title")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                }
                Text {
                    text: editor.tr("author.mode_full")
                    textFormat: Text.PlainText
                    color: Shell.theme.textDisabled
                    font.pixelSize: 11
                    font.family: "Cascadia Mono, Consolas"
                }
                Item { Layout.fillWidth: true }
                FxButton {
                    Layout.preferredHeight: 32
                    label: editor.tr("author.apply_profile")
                    enabled: Shell.author.canApplyProfile
                    onActivated: Shell.author.applyProfile()
                }
                FxButton {
                    objectName: "authorClose"
                    Layout.preferredHeight: 32
                    label: editor.tr("author.close")
                    enabled: !Shell.author.busy
                    onActivated: Shell.author.requestClose()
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

        // 主体：左表单滚动 + 右 392 固定栏
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 0

            ScrollView {
                id: formScroll
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                contentWidth: availableWidth
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }

                Item {
                    width: formScroll.availableWidth
                    implicitHeight: formColumn.implicitHeight + 28
                    ColumnLayout {
                        id: formColumn
                        x: 16
                        y: 14
                        width: parent.width - 32
                        spacing: 12

                        // 作品资料
                        AuthorGroup {
                            title: editor.tr("author.group_info")
                            GridLayout {
                                columns: 2
                                columnSpacing: 10
                                rowSpacing: 10
                                Layout.fillWidth: true
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.field.title") }
                                    AuthorLine {
                                        id: titleField
                                        objectName: "authorTitleField"
                                        fieldId: Shell.author.fieldId("title")
                                        Layout.fillWidth: true
                                    }
                                }
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.field.author") }
                                    AuthorLine {
                                        id: authorField
                                        fieldId: Shell.author.fieldId("author")
                                        Layout.fillWidth: true
                                    }
                                }
                            }
                            GridLayout {
                                columns: 3
                                columnSpacing: 10
                                rowSpacing: 10
                                Layout.fillWidth: true
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.field.version") }
                                    AuthorLine {
                                        id: versionField
                                        fieldId: Shell.author.fieldId("version")
                                        Layout.fillWidth: true
                                    }
                                }
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.field.date") }
                                    AuthorLine {
                                        id: dateField
                                        fieldId: Shell.author.fieldId("date")
                                        Layout.fillWidth: true
                                    }
                                }
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.tags") }
                                    AuthorLine {
                                        id: moduleTagField
                                        objectName: "authorModuleTagField"
                                        readOnly: true
                                        text: editor.selectedTagsText
                                        Layout.fillWidth: true
                                    }
                                }
                            }
                            FieldColumn {
                                FieldLabel { text: editor.tr("author.field.note") }
                                AuthorLine {
                                    id: noteField
                                    fieldId: Shell.author.fieldId("note")
                                    Layout.fillWidth: true
                                }
                            }
                            FieldColumn {
                                FieldLabel { text: editor.tr("author.field.full_desc") }
                                AuthorArea {
                                    id: fullDescField
                                    fieldId: Shell.author.fieldId("full_desc")
                                    Layout.fillWidth: true
                                }
                            }
                            FieldColumn {
                                FieldLabel { text: editor.tr("author.field.version_note") }
                                AuthorLine {
                                    id: versionNoteField
                                    fieldId: Shell.author.fieldId("version_note")
                                    Layout.fillWidth: true
                                }
                            }
                            Text {
                                Layout.fillWidth: true
                                text: editor.tr("author.profile_hint")
                                textFormat: Text.PlainText
                                color: Shell.theme.textDisabled
                                font.pixelSize: 12
                                wrapMode: Text.WordWrap
                            }
                        }

                        // 展示信息
                        AuthorGroup {
                            title: editor.tr("author.group_display")
                            meta: editor.tr("author.languages_max")
                            FieldColumn {
                                FieldLabel { text: editor.tr("author.languages") }
                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    Repeater {
                                        model: Shell.author.languageOptions
                                        delegate: AuthorChip {
                                            required property int index
                                            required property string label
                                            required property bool selected
                                            text: label
                                            active: selected
                                            onToggled: Shell.author.toggleLanguage(index)
                                        }
                                    }
                                }
                            }
                            FieldColumn {
                                FieldLabel { text: editor.tr("author.tags") }
                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    Repeater {
                                        model: Shell.author.tagOptions
                                        delegate: AuthorChip {
                                            required property int index
                                            required property string label
                                            required property bool selected
                                            text: label
                                            active: selected
                                            onToggled: Shell.author.toggleTag(index)
                                        }
                                    }
                                }
                            }
                        }

                        // 链接
                        AuthorGroup {
                            title: editor.tr("author.group_links")
                            GridLayout {
                                columns: 2
                                columnSpacing: 10
                                rowSpacing: 10
                                Layout.fillWidth: true
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.link_video") }
                                    AuthorLine {
                                        id: linkVideoField
                                        fieldId: Shell.author.fieldId("link_video")
                                        Layout.fillWidth: true
                                    }
                                }
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.link_bilibili") }
                                    AuthorLine {
                                        id: linkBilibiliField
                                        fieldId: Shell.author.fieldId("link_bilibili")
                                        Layout.fillWidth: true
                                    }
                                }
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.link_wtlive") }
                                    AuthorLine {
                                        id: linkWtliveField
                                        fieldId: Shell.author.fieldId("link_wtlive")
                                        Layout.fillWidth: true
                                    }
                                }
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.link_liker") }
                                    AuthorLine {
                                        id: linkLikerField
                                        fieldId: Shell.author.fieldId("link_liker")
                                        Layout.fillWidth: true
                                    }
                                }
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.link_qq_group") }
                                    AuthorLine {
                                        id: linkQqGroupField
                                        fieldId: Shell.author.fieldId("link_qq_group")
                                        Layout.fillWidth: true
                                    }
                                }
                                FieldColumn {
                                    FieldLabel { text: editor.tr("author.link_feedback") }
                                    AuthorLine {
                                        id: linkFeedbackField
                                        fieldId: Shell.author.fieldId("link_feedback")
                                        Layout.fillWidth: true
                                    }
                                }
                            }
                            Text {
                                Layout.fillWidth: true
                                text: editor.tr("author.link_hint")
                                textFormat: Text.PlainText
                                color: Shell.theme.textDisabled
                                font.pixelSize: 12
                                wrapMode: Text.WordWrap
                            }
                        }

                        // 选择封面
                        AuthorGroup {
                            title: editor.tr("author.group_cover")
                            meta: "16:10"
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 10
                                Rectangle {
                                    Layout.preferredWidth: 96
                                    Layout.preferredHeight: 60
                                    radius: 6
                                    color: Shell.theme.surfaceAlt
                                    border.width: 1
                                    border.color: Shell.theme.border
                                    clip: true
                                    Image {
                                        anchors.fill: parent
                                        source: Shell.author.effectiveCoverUrl
                                        asynchronous: true
                                        cache: false
                                        fillMode: Image.PreserveAspectCrop
                                        visible: Shell.author.effectiveCoverUrl !== ""
                                    }
                                    Text {
                                        anchors.centerIn: parent
                                        visible: Shell.author.effectiveCoverUrl === ""
                                        text: "cover.bank"
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 11
                                        font.family: "Cascadia Mono, Consolas"
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    RowLayout {
                                        spacing: 6
                                        FxButton {
                                            Layout.preferredHeight: 32
                                            label: editor.tr("author.cover_pick")
                                            enabled: Shell.author.hasWork && !Shell.author.busy
                                            onActivated: coverDialog.open()
                                        }
                                        FxButton {
                                            Layout.preferredHeight: 32
                                            label: editor.tr("author.cover_remove")
                                            enabled: Shell.author.hasCover
                                            onActivated: Shell.author.clearCover()
                                        }
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: editor.tr("author.cover_hint")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 12
                                        wrapMode: Text.WordWrap
                                    }
                                }
                            }
                        }

                        // 作品样音
                        AuthorGroup {
                            title: editor.tr("author.group_samples")
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Repeater {
                                    model: Shell.author.samples
                                    delegate: SampleRow {
                                        required property int index
                                        required property string displayName
                                        required property string sourceName
                                        required property bool selected
                                        required property bool saved
                                        name: displayName !== "" ? displayName : editor.tr("author.sample.row").replace("{index}", index + 1)
                                        source: sourceName !== "" ? sourceName
                                                                  : (selected ? editor.tr("author.sample_pending") : "")
                                        selected: selected
                                        saved: saved
                                        onPick: {
                                            editor.pendingSampleRow = index
                                            sampleDialog.open()
                                        }
                                        onPlay: Shell.author.auditionSample(index)
                                        onDrop: Shell.author.removeSample(index)
                                    }
                                }
                                Text {
                                    visible: Shell.author.samples.count === 0
                                    text: editor.tr("author.sample_empty")
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textDisabled
                                    font.pixelSize: 12
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                FxButton {
                                    Layout.preferredHeight: 32
                                    label: editor.tr("author.sample_add")
                                    enabled: Shell.author.canAddSample
                                    onActivated: Shell.author.addSample()
                                }
                                Item { Layout.fillWidth: true }
                                AuthorCheckRow {
                                    text: editor.tr("author.random_preview")
                                    checked: Shell.author.randomPreview
                                    onToggled: Shell.author.setRandomPreview(!Shell.author.randomPreview)
                                }
                            }
                            Text {
                                Layout.fillWidth: true
                                text: editor.tr("author.sample_hint")
                                textFormat: Text.PlainText
                                color: Shell.theme.textDisabled
                                font.pixelSize: 12
                                wrapMode: Text.WordWrap
                            }
                        }

                        // 选择 bank 文件
                        AuthorGroup {
                            title: editor.tr("author.group_banks")
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Repeater {
                                    model: Shell.author.bankFiles
                                    delegate: Item {
                                        required property int index
                                        required property string sourceName
                                        implicitHeight: 30
                                        Layout.fillWidth: true
                                        Rectangle {
                                            anchors.fill: parent
                                            radius: 7
                                            color: Shell.theme.surface
                                            border.width: 1
                                            border.color: Shell.theme.border
                                        }
                                        RowLayout {
                                            anchors.fill: parent
                                            anchors.leftMargin: 9
                                            anchors.rightMargin: 5
                                            spacing: 8
                                            Text {
                                                Layout.fillWidth: true
                                                text: sourceName
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textSecondary
                                                font.pixelSize: 11
                                                font.family: "Cascadia Mono, Consolas"
                                                elide: Text.ElideMiddle
                                            }
                                            FxButton {
                                                Layout.preferredHeight: 24
                                                compact: true
                                                label: editor.tr("author.bank_remove")
                                                enabled: !Shell.author.busy
                                                onActivated: Shell.author.removeBankAt(index)
                                            }
                                        }
                                    }
                                }
                                Text {
                                    visible: Shell.author.bankFiles.count === 0
                                    text: editor.tr("author.bank_empty")
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textDisabled
                                    font.pixelSize: 12
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                FxButton {
                                    Layout.preferredHeight: 32
                                    label: editor.tr("author.bank_add")
                                    enabled: Shell.author.hasWork && !Shell.author.busy
                                    onActivated: bankDialog.open()
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: editor.tr("author.bank_hint")
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textDisabled
                                    font.pixelSize: 12
                                    elide: Text.ElideRight
                                }
                            }
                        }

                        // 关联作品（既有业务，保留入口）
                        AuthorGroup {
                            title: editor.tr("author.group_related")
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                FxButton {
                                    Layout.preferredHeight: 32
                                    label: editor.tr("author.related_add")
                                    enabled: Shell.author.canAddRelated
                                    onActivated: Shell.author.addRelated()
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: editor.tr("author.related_hint")
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textDisabled
                                    font.pixelSize: 12
                                    elide: Text.ElideRight
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Repeater {
                                    model: Shell.author.relatedList
                                    delegate: Rectangle {
                                        id: relatedPanel
                                        required property int index
                                        required property QtObject modelData
                                        Layout.fillWidth: true
                                        implicitHeight: relatedBody.implicitHeight + 20
                                        radius: 8
                                        color: Shell.theme.surfaceAlt
                                        border.width: 1
                                        border.color: Shell.theme.border
                                        ColumnLayout {
                                            id: relatedBody
                                            anchors.fill: parent
                                            anchors.margins: 10
                                            spacing: 6
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 6
                                                Text {
                                                    text: editor.tr("author.related_item")
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 10
                                                }
                                                Item { Layout.fillWidth: true }
                                                FxButton {
                                                    Layout.preferredHeight: 24
                                                    compact: true
                                                    label: editor.tr("author.related_remove")
                                                    enabled: !Shell.author.busy
                                                    onActivated: Shell.author.removeRelatedAt(relatedPanel.index)
                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 6
                                                Text {
                                                    text: editor.tr("author.related_name")
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 10
                                                    Layout.preferredWidth: 64
                                                }
                                                AuthorLine {
                                                    Layout.fillWidth: true
                                                    text: modelData.name
                                                    onTextEdited: modelData.setName(text)
                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 6
                                                Text {
                                                    text: editor.tr("author.related_desc")
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 10
                                                    Layout.preferredWidth: 64
                                                }
                                                AuthorLine {
                                                    Layout.fillWidth: true
                                                    text: modelData.description
                                                    onTextEdited: modelData.setDescription(text)
                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 6
                                                Text {
                                                    text: editor.tr("author.related_link")
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 10
                                                    Layout.preferredWidth: 64
                                                }
                                                AuthorLine {
                                                    Layout.fillWidth: true
                                                    text: modelData.link
                                                    onTextEdited: modelData.setLink(text)
                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 6
                                                Image {
                                                    Layout.preferredWidth: 34
                                                    Layout.preferredHeight: 34
                                                    fillMode: Image.PreserveAspectCrop
                                                    asynchronous: true
                                                    visible: modelData.avatarSource !== ""
                                                    source: modelData.avatarSource
                                                }
                                                FxButton {
                                                    Layout.preferredHeight: 24
                                                    compact: true
                                                    label: editor.tr("author.avatar_pick")
                                                    onActivated: {
                                                        editor.pendingRelatedRow = relatedPanel.index
                                                        avatarDialog.open()
                                                    }
                                                }
                                                FxButton {
                                                    Layout.preferredHeight: 24
                                                    compact: true
                                                    label: editor.tr("author.avatar_remove")
                                                    enabled: modelData.hasAvatar || modelData.avatarSource !== ""
                                                    onActivated: modelData.clearAvatar()
                                                }
                                                Item { Layout.fillWidth: true }
                                            }
                                            Repeater {
                                                model: modelData.samples
                                                delegate: SampleRow {
                                                    required property int index
                                                    required property string displayName
                                                    required property string sourceName
                                                    required property bool selected
                                                    required property bool saved
                                                    Layout.fillWidth: true
                                                    name: displayName
                                                    source: sourceName
                                                    selected: selected
                                                    saved: saved
                                                    onPick: {
                                                        editor.pendingRelatedRow = relatedPanel.index
                                                        editor.pendingSampleRow = index
                                                        relatedSampleDialog.open()
                                                    }
                                                    onPlay: Shell.author.auditionRelated(relatedPanel.related, index)
                                                    onDrop: modelData.removeSample(index)
                                                }
                                            }
                                            FxButton {
                                                Layout.preferredHeight: 24
                                                compact: true
                                                label: editor.tr("author.sample_add")
                                                enabled: modelData.samples.count < 3
                                                onActivated: modelData.addSampleRow()
                                            }
                                        }
                                    }
                                }
                                Text {
                                    visible: Shell.author.relatedCount === 0
                                    text: editor.tr("author.related_empty")
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textDisabled
                                    font.pixelSize: 12
                                }
                            }
                        }

                        Item { Layout.preferredHeight: 2 }
                    }
                }
            }

            // 右栏：作品预览 + 兼容检查 + 检查结果
            Rectangle {
                Layout.preferredWidth: 392
                Layout.fillHeight: true
                color: "transparent"
                Rectangle {
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    width: 1
                    color: Shell.theme.border
                }
                ColumnLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 1
                    spacing: 0

                    Item {
                        Layout.fillWidth: true
                        Layout.preferredHeight: previewColumn.implicitHeight + 24
                        ColumnLayout {
                            id: previewColumn
                            x: 12
                            y: 12
                            width: parent.width - 24
                            spacing: 9
                            AuthorCardPreview { Layout.fillWidth: true }
                            Text {
                                Layout.fillWidth: true
                                text: editor.tr("author.card_hint")
                                textFormat: Text.PlainText
                                color: Shell.theme.textDisabled
                                font.pixelSize: 12
                                wrapMode: Text.WordWrap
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
                        id: compatScroll
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        contentWidth: availableWidth
                        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                        ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }

                        Item {
                            width: compatScroll.availableWidth
                            implicitHeight: compatColumn.implicitHeight + 24
                            ColumnLayout {
                                id: compatColumn
                                x: 12
                                y: 12
                                width: parent.width - 24
                                spacing: 9

                                AuthorGroup {
                                    title: editor.tr("author.group_package")
                                    meta: editor.tr("author.compat.readonly")
                                    FieldColumn {
                                        FieldLabel { text: editor.tr("author.mode_full") }
                                        RowLayout {
                                            spacing: 6
                                            AuthorChip {
                                                text: editor.tr("author.mode_full")
                                                active: Shell.author.modeIndex === 0
                                                enabled: !Shell.author.busy
                                                onToggled: Shell.author.setModeIndex(0)
                                            }
                                            AuthorChip {
                                                text: editor.tr("author.mode_split")
                                                active: Shell.author.modeIndex === 1
                                                enabled: !Shell.author.busy
                                                onToggled: Shell.author.setModeIndex(1)
                                            }
                                        }
                                    }
                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 8
                                        FieldLabel { text: editor.tr("author.compat.options") }
                                        AuthorCheckRow {
                                            text: editor.tr("author.info_bank")
                                            checked: Shell.author.infoBank
                                            onToggled: Shell.author.setInfoBank(!Shell.author.infoBank)
                                        }
                                        AuthorCheckRow {
                                            text: editor.tr("author.cover_bank")
                                            checked: Shell.author.coverBank
                                            onToggled: Shell.author.setCoverBank(!Shell.author.coverBank)
                                        }
                                    }
                                    FieldColumn {
                                        FieldLabel { text: editor.tr("author.output") }
                                        RowLayout {
                                            spacing: 8
                                            AuthorLine {
                                                id: outputField
                                                Layout.fillWidth: true
                                                readOnly: true
                                                text: Shell.author.outputPath
                                            }
                                            FxButton {
                                                Layout.preferredHeight: 30
                                                label: editor.tr("author.output_pick")
                                                enabled: Shell.author.hasWork && !Shell.author.busy
                                                onActivated: Shell.author.modeIndex === 0
                                                             ? outputFileDialog.open() : outputFolderDialog.open()
                                            }
                                        }
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 9
                                        Rectangle {
                                            Layout.preferredWidth: 2
                                            Layout.fillHeight: true
                                            Layout.minimumHeight: 34
                                            color: Shell.theme.borderStrong
                                        }
                                        Text {
                                            Layout.fillWidth: true
                                            text: editor.tr("author.package_hint")
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textDisabled
                                            font.pixelSize: 12
                                            wrapMode: Text.WordWrap
                                        }
                                    }
                                    FxButton {
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: 34
                                        label: editor.tr("author.check")
                                        enabled: Shell.author.hasWork && !Shell.author.busy
                                        onActivated: Shell.author.runCheck()
                                    }
                                }

                                AuthorGroup {
                                    title: editor.tr("author.group_check")
                                    Rectangle {
                                        Layout.fillWidth: true
                                        implicitHeight: planText.implicitHeight + 20
                                        radius: 8
                                        color: Shell.theme.surfaceAlt
                                        Text {
                                            id: planText
                                            x: 10
                                            y: 10
                                            width: parent.width - 20
                                            text: Shell.author.planReport
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: 12
                                            lineHeight: 1.6
                                            wrapMode: Text.WordWrap
                                        }
                                    }
                                }
                                Item { Layout.preferredHeight: 2 }
                            }
                        }
                    }
                }
            }
        }

        // 底部动作条
        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: 57
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                height: 1
                color: Shell.theme.border
            }
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 16
                anchors.rightMargin: 16
                spacing: 8
                Text {
                    Layout.fillWidth: true
                    text: Shell.author.errorLabel !== "" ? Shell.author.errorLabel : Shell.author.statusLabel
                    textFormat: Text.PlainText
                    color: Shell.author.errorLabel !== "" ? Shell.theme.danger : Shell.theme.textDisabled
                    font.pixelSize: 11
                    elide: Text.ElideRight
                }
                FxButton {
                    objectName: "authorSave"
                    Layout.preferredHeight: 32
                    label: editor.tr("author.primary.save")
                    enabled: Shell.author.hasWork && !Shell.author.busy
                    onActivated: editor.saveDraft()
                }
                FxButton {
                    objectName: "authorSaveContinue"
                    Layout.preferredHeight: 32
                    label: editor.tr("author.primary.save_next")
                    enabled: Shell.author.hasWork && !Shell.author.busy
                    onActivated: editor.saveDraft()
                }
                PrimaryButton {
                    objectName: "authorPrimary"
                    Layout.preferredHeight: 32
                    label: editor.tr("author.primary.export")
                    enabled: Shell.author.hasWork && !Shell.author.busy
                    onActivated: Shell.author.exportPackage()
                }
            }
        }
    }

    // 单页布局没有「上一步/下一步」，两个保存动作都固定走保存分支
    function saveDraft() {
        Shell.author.setStep(0)
        Shell.author.primaryAction()
    }

    // 覆盖确认 / 离开确认（模态家族：遮罩 + 一个决定 + 次要在左）
    FxDialog {
        objectName: "authorConfirm"
        visible: Shell.author.confirmVisible
        title: Shell.author.confirmTitle
        description: Shell.author.confirmText
        // 覆盖确认是破坏性动作；离开确认只是信息（i）
        danger: Shell.author.confirmDiscardText === ""
        closePolicy: Popup.NoAutoClose
        onEscapePressed: Shell.author.cancelConfirm()
        actions: [
            FxButton {
                Layout.preferredHeight: 29
                label: Shell.author.confirmCancelText
                onActivated: Shell.author.cancelConfirm()
            },
            FxButton {
                visible: Shell.author.confirmDiscardText !== ""
                         && Shell.author.confirmAcceptText !== Shell.author.confirmCancelText
                Layout.preferredHeight: 29
                label: Shell.author.confirmDiscardText
                onActivated: Shell.author.discardAndClose()
            },
            PrimaryButton {
                Layout.preferredHeight: 29
                label: Shell.author.confirmAcceptText
                onActivated: Shell.author.acceptConfirm()
            }
        ]
    }

    // 表单回填（命令式；字段非绑定，见文件头注释）。
    Connections {
        target: Shell.author
        function onFormLoaded() {
            titleField.text = Shell.author.title
            authorField.text = Shell.author.authorName
            versionField.text = Shell.author.version
            dateField.text = Shell.author.date
            noteField.text = Shell.author.note
            fullDescField.text = Shell.author.fullDesc
            versionNoteField.text = Shell.author.versionNote
            linkVideoField.text = Shell.author.linkVideo
            linkWtliveField.text = Shell.author.linkWtlive
            linkBilibiliField.text = Shell.author.linkBilibili
            linkLikerField.text = Shell.author.linkLiker
            linkQqGroupField.text = Shell.author.linkQqGroup
            linkFeedbackField.text = Shell.author.linkFeedback
        }
    }
}
