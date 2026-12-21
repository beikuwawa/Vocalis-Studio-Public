// AimerWT 作品适配覆盖层（M4 B6）：同窗 Popup（modal + dim），绝不新窗。
//
// 三步编辑（作品信息 / 封面与试听 / 兼容检查）+ 右侧识别信息卡（纯展示，不执行
// 外链/下载）。语义照搬 Widgets 版（docs/author_adaptation.md）：表单权威在客户端、
// 保存/草稿走 author.* op（revision CAS）、离开未保存修改三选（保存/放弃/取消）、
// 覆盖已发布目标须显式确认。表单控件**非绑定**：C++ 发 formLoaded() 后命令式回填，
// 用户键入经 onTextEdited 上行（避免服务回填与用户编辑互相打断绑定）。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
// qmllint disable import
// Qt 6.7.3 的 qmltypes 把 FileDialog 同时登记在 QtQuick.Dialogs 与 QtQuick.Controls。
import QtQuick.Dialogs
// qmllint enable import
import Vocalis 1.0

Popup {
    id: overlay

    // 文件选择器的挂起目标（选完回调落回对应行/关联行）。
    property int pendingSampleRow: -1
    property int pendingRelatedRow: -1

    modal: true
    dim: true
    anchors.centerIn: Overlay.overlay
    width: 1020
    height: 680
    closePolicy: Popup.NoAutoClose
    padding: 0
    onAboutToShow: Shell.author.begin()
    onClosed: Shell.author.end()

    FileDialog {
        id: coverDialog
        title: (I18n.language !== "" ? I18n.text("author.pick_cover") : "")
        nameFilters: [(I18n.language !== "" ? I18n.text("author.filter_image") : "")]
        onAccepted: Shell.author.chooseCover(selectedFile)
    }
    FileDialog {
        id: sampleDialog
        title: (I18n.language !== "" ? I18n.text("author.pick_sample") : "")
        nameFilters: [(I18n.language !== "" ? I18n.text("author.filter_audio") : "")]
        onAccepted: Shell.author.chooseSample(overlay.pendingSampleRow, selectedFile)
    }
    FileDialog {
        id: avatarDialog
        title: (I18n.language !== "" ? I18n.text("author.pick_avatar") : "")
        nameFilters: [(I18n.language !== "" ? I18n.text("author.filter_image") : "")]
        onAccepted: Shell.author.chooseRelatedAvatar(overlay.pendingRelatedRow, selectedFile)
    }
    FileDialog {
        id: relatedSampleDialog
        title: (I18n.language !== "" ? I18n.text("author.pick_sample") : "")
        nameFilters: [(I18n.language !== "" ? I18n.text("author.filter_audio") : "")]
        onAccepted: Shell.author.chooseRelatedSample(overlay.pendingRelatedRow, overlay.pendingSampleRow, selectedFile)
    }
    FileDialog {
        id: bankDialog
        title: (I18n.language !== "" ? I18n.text("author.pick_bank") : "")
        nameFilters: [(I18n.language !== "" ? I18n.text("author.filter_bank") : "")]
        fileMode: FileDialog.OpenFiles
        onAccepted: Shell.author.addBankFiles(selectedFiles)
    }
    FileDialog {
        id: outputFileDialog
        title: (I18n.language !== "" ? I18n.text("author.pick_output") : "")
        nameFilters: [(I18n.language !== "" ? I18n.text("author.filter_bank") : "")]
        onAccepted: Shell.author.chooseOutputFile(selectedFile)
    }
    FolderDialog {
        id: outputFolderDialog
        title: (I18n.language !== "" ? I18n.text("author.pick_output") : "")
        onAccepted: Shell.author.chooseOutputFolder(selectedFolder)
    }

    // ---- 小组件（零 JS：状态全部来自 Shell.author）----
    component FieldLabel: Text {
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
        font.weight: Font.Medium
    }

    component AuthorLine: FxTextField {
        id: lineField
        property int fieldId

        onTextEdited: Shell.author.setField(fieldId, text)
    }

    component AuthorArea: TextArea {
        id: areaField
        property int fieldId
        leftPadding: Shell.theme.spaceMd
        rightPadding: Shell.theme.spaceMd
        topPadding: Shell.theme.spaceSm
        bottomPadding: Shell.theme.spaceSm
        font.pixelSize: Shell.theme.fontBody
        font.weight: Font.Normal
        color: Shell.theme.text
        wrapMode: TextArea.WordWrap
        background: Rectangle {
            radius: Shell.theme.radiusMd
            color: Shell.theme.surfaceAlt
            border.width: 1
            border.color: areaField.activeFocus ? Shell.theme.accent : Shell.theme.border
        }
        onTextChanged: if (activeFocus) Shell.author.setField(fieldId, text)
    }

    component AuthorChip: Rectangle {
        id: chip
        property string text
        property bool active
        signal toggled()
        width: chipText.implicitWidth + 26
        height: 32
        radius: Shell.theme.radiusPill
        color: active ? Shell.theme.tint : Shell.theme.surface
        border.width: 1
        border.color: active ? Shell.theme.accent : Shell.theme.border
        opacity: enabled ? 1 : 0.45
        Text {
            id: chipText
            anchors.centerIn: parent
            text: chip.text
            color: chip.active ? Shell.theme.accentText : Shell.theme.text
            font.pixelSize: Shell.theme.fontCaption
        }
        TapHandler { onTapped: chip.toggled() }
    }

    component AuthorGroup: Rectangle {
        id: groupFrame
        default property alias content: groupBox.data
        property string title
        radius: Shell.theme.radiusLg
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border
        implicitHeight: groupBox.implicitHeight + 28
        ColumnLayout {
            id: groupBox
            anchors.fill: parent
            anchors.margins: 14
            spacing: 8
            Text {
                text: groupFrame.title
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
            }
        }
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
        height: 34
        RowLayout {
            anchors.fill: parent
            spacing: Shell.theme.spaceSm
            Text {
                text: sampleRow.source
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Text {
                text: sampleRow.saved ? (I18n.language !== "" ? I18n.text("author.sample_saved") : "") : ""
                visible: sampleRow.saved
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
            }
            FxButton { label: (I18n.language !== "" ? I18n.text("author.sample_pick") : ""); onActivated: sampleRow.pick() }
            FxButton {
                label: (I18n.language !== "" ? I18n.text("author.sample_play") : "")
                enabled: sampleRow.source !== ""
                onActivated: sampleRow.play()
            }
            FxButton {
                label: (I18n.language !== "" ? I18n.text("author.sample_drop") : "")
                enabled: sampleRow.selected
                onActivated: sampleRow.drop()
            }
        }
    }

    background: Rectangle {
        color: Shell.theme.bg
        radius: Shell.theme.radiusLg
        border.width: 1
        border.color: Shell.theme.border
    }

    contentItem: ColumnLayout {
        spacing: Shell.theme.spaceSm

        // ---- 头部 ----
        RowLayout {
            Layout.fillWidth: true
            Layout.margins: 16
            spacing: Shell.theme.spaceMd
            Text {
                text: (I18n.language !== "" ? I18n.text("author.title") : "")
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontTitle
                font.weight: Font.DemiBold
            }
            Item { Layout.fillWidth: true }
            FxButton {
                objectName: "authorClose"
                label: (I18n.language !== "" ? I18n.text("author.close") : "")
                enabled: !Shell.author.busy
                onActivated: Shell.author.requestClose()
            }
        }

        // ---- 步骤条 ----
        RowLayout {
            objectName: "authorStepBar"
            Layout.fillWidth: true
            Layout.leftMargin: 16
            Layout.rightMargin: 16
            spacing: Shell.theme.spaceSm
            Repeater {
                model: Shell.author.stepLabels
                delegate: AuthorChip {
                    required property int index
                    required property string modelData
                    text: modelData
                    active: Shell.author.step === index
                    enabled: !Shell.author.busy
                    onToggled: Shell.author.step = index
                }
            }
            Item { Layout.fillWidth: true }
            Text {
                text: Shell.author.jobText
                visible: Shell.author.busy
                color: Shell.theme.accent
                font.pixelSize: Shell.theme.fontCaption
            }
        }

        // ---- 主体：三步表单 + 右侧卡片 ----
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.leftMargin: 16
            Layout.rightMargin: 16
            spacing: Shell.theme.spaceLg

            StackLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                currentIndex: Shell.author.step

                // ============ 步骤 1：作品信息 ============
                ScrollView {
                    id: infoScroll
                    ScrollBar.vertical: VScrollBar { }
                    contentWidth: availableWidth
                    clip: true

                    ColumnLayout {
                        width: infoScroll.availableWidth
                        spacing: Shell.theme.spaceSm

                        AuthorGroup {
                            title: (I18n.language !== "" ? I18n.text("author.group_info") : "")
                            Layout.fillWidth: true
                            FieldLabel { text: (I18n.language !== "" ? I18n.text("author.field.title") : "") }
                            AuthorLine { id: titleField; fieldId: Shell.author.fieldId("title"); Layout.fillWidth: true }
                            GridLayout {
                                columns: 3
                                columnSpacing: 12
                                rowSpacing: 8
                                Layout.fillWidth: true
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.field.author") : "") }
                                    AuthorLine { id: authorField; fieldId: Shell.author.fieldId("author"); Layout.fillWidth: true }
                                }
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.field.version") : "") }
                                    AuthorLine { id: versionField; fieldId: Shell.author.fieldId("version"); Layout.fillWidth: true }
                                }
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.field.date") : "") }
                                    AuthorLine { id: dateField; fieldId: Shell.author.fieldId("date"); Layout.fillWidth: true }
                                }
                            }
                            FieldLabel { text: (I18n.language !== "" ? I18n.text("author.field.note") : "") }
                            AuthorLine { id: noteField; fieldId: Shell.author.fieldId("note"); Layout.fillWidth: true }
                            GridLayout {
                                columns: 2
                                columnSpacing: 12
                                Layout.fillWidth: true
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.field.full_desc") : "") }
                                    AuthorArea { id: fullDescField; fieldId: Shell.author.fieldId("full_desc"); Layout.preferredHeight: 72; Layout.fillWidth: true }
                                }
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.field.version_note") : "") }
                                    AuthorArea { id: versionNoteField; fieldId: Shell.author.fieldId("version_note"); Layout.preferredHeight: 72; Layout.fillWidth: true }
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("author.apply_profile") : "")
                                    enabled: Shell.author.canApplyProfile
                                    onActivated: Shell.author.applyProfile()
                                }
                                Text {
                                    text: (I18n.language !== "" ? I18n.text("author.profile_hint") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                    Layout.fillWidth: true
                                }
                            }
                        }

                        AuthorGroup {
                            title: (I18n.language !== "" ? I18n.text("author.group_display") : "")
                            Layout.fillWidth: true
                            FieldLabel { text: (I18n.language !== "" ? I18n.text("author.languages") : "") }
                            Flow {
                                spacing: 8
                                Layout.fillWidth: true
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
                            FieldLabel { text: (I18n.language !== "" ? I18n.text("author.tags") : "") }
                            Flow {
                                spacing: 8
                                Layout.fillWidth: true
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

                        AuthorGroup {
                            title: (I18n.language !== "" ? I18n.text("author.group_links") : "")
                            Layout.fillWidth: true
                            GridLayout {
                                columns: 2
                                columnSpacing: 12
                                rowSpacing: 8
                                Layout.fillWidth: true
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.link_video") : "") }
                                    AuthorLine { id: linkVideoField; fieldId: Shell.author.fieldId("link_video"); Layout.fillWidth: true }
                                }
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.link_wtlive") : "") }
                                    AuthorLine { id: linkWtliveField; fieldId: Shell.author.fieldId("link_wtlive"); Layout.fillWidth: true }
                                }
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.link_bilibili") : "") }
                                    AuthorLine { id: linkBilibiliField; fieldId: Shell.author.fieldId("link_bilibili"); Layout.fillWidth: true }
                                }
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.link_liker") : "") }
                                    AuthorLine { id: linkLikerField; fieldId: Shell.author.fieldId("link_liker"); Layout.fillWidth: true }
                                }
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.link_qq_group") : "") }
                                    AuthorLine { id: linkQqGroupField; fieldId: Shell.author.fieldId("link_qq_group"); Layout.fillWidth: true }
                                }
                                ColumnLayout {
                                    spacing: 4
                                    Layout.fillWidth: true
                                    FieldLabel { text: (I18n.language !== "" ? I18n.text("author.link_feedback") : "") }
                                    AuthorLine { id: linkFeedbackField; fieldId: Shell.author.fieldId("link_feedback"); Layout.fillWidth: true }
                                }
                            }
                            Text {
                                text: (I18n.language !== "" ? I18n.text("author.link_hint") : "")
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }
                        }
                        Item { Layout.preferredHeight: 4 }
                    }
                }

                // ============ 步骤 2：封面与试听 ============
                ScrollView {
                    id: mediaScroll
                    ScrollBar.vertical: VScrollBar { }
                    contentWidth: availableWidth
                    clip: true

                    ColumnLayout {
                        width: mediaScroll.availableWidth
                        spacing: Shell.theme.spaceSm

                        AuthorGroup {
                            title: (I18n.language !== "" ? I18n.text("author.group_cover") : "")
                            Layout.fillWidth: true
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("author.cover_pick") : "")
                                    enabled: Shell.author.hasWork && !Shell.author.busy
                                    onActivated: coverDialog.open()
                                }
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("author.cover_remove") : "")
                                    enabled: Shell.author.hasCover
                                    onActivated: Shell.author.clearCover()
                                }
                                Text {
                                    text: Shell.author.coverLabel
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideMiddle
                                    Layout.fillWidth: true
                                }
                            }
                            Text {
                                text: (I18n.language !== "" ? I18n.text("author.cover_hint") : "")
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }
                        }

                        AuthorGroup {
                            title: (I18n.language !== "" ? I18n.text("author.group_samples") : "")
                            Layout.fillWidth: true
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("author.sample_add") : "")
                                    enabled: Shell.author.canAddSample
                                    onActivated: Shell.author.addSample()
                                }
                                Text {
                                    text: (I18n.language !== "" ? I18n.text("author.sample_hint") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                    Layout.fillWidth: true
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Repeater {
                                    model: Shell.author.samples
                                    delegate: SampleRow {
                                        required property int index
                                        required property string displayName
                                        required property string sourceName
                                        required property bool selected
                                        required property bool saved
                                        Layout.fillWidth: true
                                        name: displayName
                                        source: sourceName !== "" ? sourceName
                                                                  : (selected ? (I18n.language !== "" ? I18n.text("author.sample_pending") : "") : "")
                                        selected: selected
                                        saved: saved
                                        onPick: {
                                            overlay.pendingSampleRow = index
                                            sampleDialog.open()
                                        }
                                        onPlay: Shell.author.auditionSample(index)
                                        onDrop: Shell.author.removeSample(index)
                                    }
                                }
                                Text {
                                    visible: Shell.author.samples.count === 0
                                    text: (I18n.language !== "" ? I18n.text("author.sample_empty") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                }
                            }
                            AuthorChip {
                                text: (I18n.language !== "" ? I18n.text("author.random_preview") : "")
                                active: Shell.author.randomPreview
                                enabled: !Shell.author.busy
                                onToggled: Shell.author.setRandomPreview(!Shell.author.randomPreview)
                            }
                        }

                        AuthorGroup {
                            title: (I18n.language !== "" ? I18n.text("author.group_related") : "")
                            Layout.fillWidth: true
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("author.related_add") : "")
                                    enabled: Shell.author.canAddRelated
                                    onActivated: Shell.author.addRelated()
                                }
                                Text {
                                    text: (I18n.language !== "" ? I18n.text("author.related_hint") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                    Layout.fillWidth: true
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Repeater {
                                    model: Shell.author.relatedList
                                    delegate: Rectangle {
                                        id: relatedPanel
                                        required property int index
                                        required property QtObject modelData
                                        
                                        Layout.fillWidth: true
                                        implicitHeight: relatedBody.implicitHeight + 20
                                        radius: Shell.theme.radiusMd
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
                                                spacing: Shell.theme.spaceSm
                                                Text {
                                                    text: (I18n.language !== "" ? I18n.text("author.related_item") : "")
                                                    color: Shell.theme.textSecondary
                                                    font.pixelSize: Shell.theme.fontMicro
                                                }
                                                Item { Layout.fillWidth: true }
                                                FxButton {
                                                    label: (I18n.language !== "" ? I18n.text("author.related_remove") : "")
                                                    enabled: !Shell.author.busy
                                                    onActivated: Shell.author.removeRelatedAt(relatedPanel.index)
                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 8
                                                Text {
                                                    text: (I18n.language !== "" ? I18n.text("author.related_name") : "")
                                                    color: Shell.theme.textSecondary
                                                    font.pixelSize: Shell.theme.fontMicro
                                                }
                                                FxTextField {
                                                    id: relatedName
                                                    Layout.fillWidth: true
                                                    text: modelData.name
                                                    onTextEdited: modelData.setName(text)

                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 8
                                                Text {
                                                    text: (I18n.language !== "" ? I18n.text("author.related_desc") : "")
                                                    color: Shell.theme.textSecondary
                                                    font.pixelSize: Shell.theme.fontMicro
                                                }
                                                FxTextField {
                                                    Layout.fillWidth: true
                                                    text: modelData.description
                                                    onTextEdited: modelData.setDescription(text)

                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 8
                                                Text {
                                                    text: (I18n.language !== "" ? I18n.text("author.related_link") : "")
                                                    color: Shell.theme.textSecondary
                                                    font.pixelSize: Shell.theme.fontMicro
                                                }
                                                FxTextField {
                                                    Layout.fillWidth: true
                                                    text: modelData.link
                                                    onTextEdited: modelData.setLink(text)

                                                }
                                            }
                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: Shell.theme.spaceSm
                                                Image {
                                                    Layout.preferredWidth: 44
                                                    Layout.preferredHeight: 44
                                                    fillMode: Image.PreserveAspectCrop
                                                    asynchronous: true
                                                    visible: modelData.avatarSource !== ""
                                                    source: modelData.avatarSource
                                                }
                                                FxButton {
                                                    label: (I18n.language !== "" ? I18n.text("author.avatar_pick") : "")
                                                    onActivated: {
                                                        overlay.pendingRelatedRow = relatedPanel.index
                                                        avatarDialog.open()
                                                    }
                                                }
                                                FxButton {
                                                    label: (I18n.language !== "" ? I18n.text("author.avatar_remove") : "")
                                                    enabled: modelData.hasAvatar
                                                             || modelData.avatarSource !== ""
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
                                                        overlay.pendingRelatedRow = relatedPanel.index
                                                        overlay.pendingSampleRow = index
                                                        relatedSampleDialog.open()
                                                    }
                                                    onPlay: Shell.author.auditionRelated(relatedPanel.related, index)
                                                    onDrop: modelData.removeSample(index)
                                                }
                                            }
                                            FxButton {
                                                label: (I18n.language !== "" ? I18n.text("author.sample_add") : "")
                                                enabled: modelData.samples.count < 3
                                                onActivated: modelData.addSampleRow()
                                            }
                                        }
                                    }
                                }
                                Text {
                                    visible: Shell.author.relatedCount === 0
                                    text: (I18n.language !== "" ? I18n.text("author.related_empty") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                }
                            }
                        }
                        Item { Layout.preferredHeight: 4 }
                    }
                }

                // ============ 步骤 3：兼容检查 ============
                ScrollView {
                    id: checkScroll
                    ScrollBar.vertical: VScrollBar { }
                    contentWidth: availableWidth
                    clip: true

                    ColumnLayout {
                        width: checkScroll.availableWidth
                        spacing: Shell.theme.spaceSm

                        AuthorGroup {
                            title: (I18n.language !== "" ? I18n.text("author.group_package") : "")
                            Layout.fillWidth: true
                            Text {
                                text: (I18n.language !== "" ? I18n.text("author.package_hint") : "")
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                Text {
                                    text: (I18n.language !== "" ? I18n.text("author.output") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                }
                                Text {
                                    text: Shell.author.outputPath
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontCaption
                                    elide: Text.ElideMiddle
                                    Layout.fillWidth: true
                                }
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("author.output_pick") : "")
                                    enabled: Shell.author.hasWork && !Shell.author.busy
                                    onActivated: Shell.author.modeIndex === 0
                                                 ? outputFileDialog.open() : outputFolderDialog.open()
                                }
                            }
                            RowLayout {
                                spacing: 8
                                AuthorChip {
                                    text: (I18n.language !== "" ? I18n.text("author.mode_full") : "")
                                    active: Shell.author.modeIndex === 0
                                    enabled: !Shell.author.busy
                                    onToggled: Shell.author.setModeIndex(0)
                                }
                                AuthorChip {
                                    text: (I18n.language !== "" ? I18n.text("author.mode_split") : "")
                                    active: Shell.author.modeIndex === 1
                                    enabled: !Shell.author.busy
                                    onToggled: Shell.author.setModeIndex(1)
                                }
                            }
                            RowLayout {
                                spacing: 8
                                AuthorChip {
                                    text: (I18n.language !== "" ? I18n.text("author.info_bank") : "")
                                    active: Shell.author.infoBank
                                    enabled: !Shell.author.busy
                                    onToggled: Shell.author.setInfoBank(!Shell.author.infoBank)
                                }
                                AuthorChip {
                                    text: (I18n.language !== "" ? I18n.text("author.cover_bank") : "")
                                    active: Shell.author.coverBank
                                    enabled: !Shell.author.busy
                                    onToggled: Shell.author.setCoverBank(!Shell.author.coverBank)
                                }
                            }
                        }

                        AuthorGroup {
                            title: (I18n.language !== "" ? I18n.text("author.group_banks") : "")
                            Layout.fillWidth: true
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Shell.theme.spaceSm
                                FxButton {
                                    label: (I18n.language !== "" ? I18n.text("author.bank_add") : "")
                                    enabled: Shell.author.hasWork && !Shell.author.busy
                                    onActivated: bankDialog.open()
                                }
                                Text {
                                    text: (I18n.language !== "" ? I18n.text("author.bank_hint") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                    elide: Text.ElideRight
                                    Layout.fillWidth: true
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Repeater {
                                    model: Shell.author.bankFiles
                                    delegate: RowLayout {
                                        required property int index
                                        required property string sourceName
                                        Layout.fillWidth: true
                                        Text {
                                            text: sourceName
                                            color: Shell.theme.text
                                            font.pixelSize: Shell.theme.fontCaption
                                            elide: Text.ElideMiddle
                                            Layout.fillWidth: true
                                        }
                                        FxButton {
                                            label: (I18n.language !== "" ? I18n.text("author.bank_remove") : "")
                                            enabled: !Shell.author.busy
                                            onActivated: Shell.author.removeBankAt(index)
                                        }
                                    }
                                }
                                Text {
                                    visible: Shell.author.bankFiles.count === 0
                                    text: (I18n.language !== "" ? I18n.text("author.bank_empty") : "")
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontMicro
                                }
                            }
                        }

                        AuthorGroup {
                            title: (I18n.language !== "" ? I18n.text("author.group_check") : "")
                            Layout.fillWidth: true
                            FxButton {
                                label: (I18n.language !== "" ? I18n.text("author.check") : "")
                                enabled: Shell.author.hasWork && !Shell.author.busy
                                onActivated: Shell.author.runCheck()
                            }
                            Text {
                                text: Shell.author.planReport
                                visible: Shell.author.planReport !== ""
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }
                        }
                        Item { Layout.preferredHeight: 4 }
                    }
                }
            }

            // ---- 右侧识别信息卡 ----
            Rectangle {
                Layout.preferredWidth: 300
                Layout.fillHeight: true
                radius: Shell.theme.radiusLg
                color: Shell.theme.surface
                border.width: 1
                border.color: Shell.theme.border

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 14
                    spacing: Shell.theme.spaceSm

                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 150
                        radius: Shell.theme.radiusMd
                        color: Shell.theme.surfaceAlt
                        clip: true
                        Image {
                            anchors.fill: parent
                            fillMode: Image.PreserveAspectCrop
                            asynchronous: true
                            source: Shell.author.cardCoverSource
                            visible: Shell.author.cardCoverSource !== ""
                        }
                        Text {
                            anchors.centerIn: parent
                            text: (I18n.language !== "" ? I18n.text("author.card_no_cover") : "")
                            visible: Shell.author.cardCoverSource === ""
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                        }
                    }

                    Text {
                        text: Shell.author.cardTitle
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontSubtitle
                        font.weight: Font.DemiBold
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }
                    Text {
                        text: Shell.author.cardSubtitle
                        visible: Shell.author.cardSubtitle !== ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.fillWidth: true
                    }
                    Text {
                        text: Shell.author.cardMeta
                        visible: Shell.author.cardMeta !== ""
                        color: Shell.theme.accent
                        font.pixelSize: Shell.theme.fontMicro
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }
                    Text {
                        text: Shell.author.cardNote
                        visible: Shell.author.cardNote !== ""
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontMicro
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }
                    Text {
                        text: Shell.author.cardSamples
                        visible: Shell.author.cardSamples !== ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }
                    Text {
                        text: Shell.author.cardRelated
                        visible: Shell.author.cardRelated !== ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }
                    Text {
                        text: Shell.author.cardLinks
                        visible: Shell.author.cardLinks !== ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        Layout.fillWidth: true
                    }
                    Item { Layout.fillHeight: true }
                    Text {
                        text: (I18n.language !== "" ? I18n.text("author.card_hint") : "")
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }
                }
            }
        }

        // ---- 底部：错误 + 状态 + 页脚 ----
        ColumnLayout {
            Layout.fillWidth: true
            Layout.margins: 16
            spacing: 6
            Text {
                text: Shell.author.errorLabel
                visible: Shell.author.errorLabel !== ""
                color: Shell.theme.danger
                font.pixelSize: Shell.theme.fontMicro
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                FxButton {
                    objectName: "authorBack"
                    label: (I18n.language !== "" ? I18n.text("author.back") : "")
                    visible: Shell.author.canGoBack
                    enabled: !Shell.author.busy
                    onActivated: Shell.author.goBack()
                }
                Item { Layout.fillWidth: true }
                Text {
                    text: Shell.author.statusLabel
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    elide: Text.ElideRight
                    Layout.maximumWidth: 480
                }
                FxButton {
                    label: (I18n.language !== "" ? I18n.text("author.cancel_job") : "")
                    visible: Shell.author.busy
                    onActivated: Shell.author.cancelJob()
                }
                FxButton {
                    objectName: "authorPrimary"
                    label: Shell.author.primaryLabel
                    mode: 3
                    enabled: Shell.author.hasWork && !Shell.author.busy
                    onActivated: Shell.author.primaryAction()
                }
            }
        }
    }

    // ---- 覆盖确认（替换目标 / 离开未保存修改）----
    Popup {
        id: confirmPopup
        visible: Shell.author.confirmVisible
        modal: true
        dim: true
        anchors.centerIn: Overlay.overlay
        width: 460
        closePolicy: Popup.NoAutoClose
        background: Rectangle {
            color: Shell.theme.surface
            radius: Shell.theme.radiusLg
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: Shell.theme.spaceMd
            Text {
                text: Shell.author.confirmTitle
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                Layout.fillWidth: true
            }
            Text {
                text: Shell.author.confirmText
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm
                Item { Layout.fillWidth: true }
                FxButton {
                    objectName: "authorConfirmCancel"
                    label: Shell.author.confirmCancelText
                    onActivated: Shell.author.cancelConfirm()
                }
                FxButton {
                    label: Shell.author.confirmDiscardText
                    visible: Shell.author.confirmDiscardText !== ""
                             && Shell.author.confirmAcceptText !== Shell.author.confirmCancelText
                    onActivated: Shell.author.discardAndClose()
                }
                FxButton { label: Shell.author.confirmAcceptText; mode: 3; onActivated: Shell.author.acceptConfirm() }
            }
        }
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
        function onCloseRequested() { overlay.close() }
    }
}
