// 设置覆盖层（M4 B3）：同窗 Popup（modal + dim），绝不新窗（handoff §10.11 单窗纪律）。
//
// 纪律（frontend_qml.md §3）：零 JS——字段编辑回传「单 invokable 调用」；文件/
// 目录选择器的 QUrl→路径转换全部在 C++；输入框用分组式 Binding（when: !dirty）
// 回显服务快照——用户键入的隐式赋值只打破这一层门控绑定，reload 后自动恢复；
// ComboBox 的 currentIndex 用分组式 Binding 跟踪 C++ 值，滚轮不换选中（AGENTS.md：
// 页面滚动不得误改参数）。dirty 时 closePolicy=NoAutoClose：Esc 不丢改动，
// 关闭走内联确认条（不是第二个窗口）。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
// qmllint disable import
// Qt 6.7.3 的 qmltypes 把 FileDialog/FolderDialog 同时登记在 QtQuick.Dialogs 与
// QtQuick.Controls（Qt 侧重复登记），qmllint 对本行报 ambiguous type；运行时无碍。
import QtQuick.Dialogs
// qmllint enable import
import Vocalis 1.0

Popup {
    id: settingsOverlay

    modal: true
    dim: true
    // 同上：Esc 处理依赖弹窗的活动焦点，modal 不会自动给焦点。
    focus: true
    anchors.centerIn: Overlay.overlay
    width: 760
    height: 560
    closePolicy: Shell.settings.dirty ? Popup.NoAutoClose : Popup.CloseOnEscape
    onAboutToShow: Shell.settings.reload()
    onClosed: Shell.settings.cancelClose()

    // 关闭按钮/脏关闭确认经 C++ 发 closeRequested；此前无人接→「关闭」无效，
    // 模态覆盖层只能靠 Esc 退出（2026-10-30 真窗走查发现）。
    Connections {
        target: Shell.settings
        function onCloseRequested() { settingsOverlay.close() }
    }

    FileDialog {
        id: avatarDialog
        title: Shell.settings.labelAvatarChange
        nameFilters: [Shell.settings.labelFilterImages]
        onAccepted: Shell.settings.setAvatarSource(selectedFile)
    }
    FileDialog {
        id: exeDialog
        title: Shell.settings.labelChooseExe
        nameFilters: [Shell.settings.labelFilterExe]
        onAccepted: Shell.settings.setGeneralFieldUrl("fmod_executable", selectedFile)
    }
    FileDialog {
        id: fsproDialog
        title: Shell.settings.labelChooseFspro
        nameFilters: [Shell.settings.labelFilterFspro]
        onAccepted: Shell.settings.setGeneralFieldUrl("fmod_project", selectedFile)
    }
    FolderDialog {
        id: parentDialog
        title: Shell.settings.labelChoose
        onAccepted: Shell.settings.setGeneralFieldUrl("project_parent", selectedFolder)
    }

    // 弹窗底板：半透明面 + 细边（不用逐卡折射 shader——Popup 的 background 换 Item
    // 会让 contentItem 与底板错位；弹窗本来就在 dim 遮罩上，半透明已足够「玻璃」）。
    background: Rectangle {
        color: Qt.rgba(Shell.theme.surface.r, Shell.theme.surface.g,
                       Shell.theme.surface.b, 0.94)
        radius: Shell.theme.radiusLg
        border.width: 1
        border.color: Shell.theme.border
    }

    contentItem: ColumnLayout {
        spacing: Shell.theme.spaceMd
        // 剩余 Basic 控件（ScrollView/Dialog）读 palette；输入框/下拉已改走
        // FxTextField/FxComboBox 的主题令牌（字体/高度/边框一致）。
        palette {
            base: Shell.theme.surface
            text: Shell.theme.text
            windowText: Shell.theme.text
            buttonText: Shell.theme.text
            button: Shell.theme.surfaceAlt
            mid: Shell.theme.border
            placeholderText: Shell.theme.textSecondary
            highlight: Shell.theme.accent
            highlightedText: Shell.theme.onAccent
        }

        // ---- 标题 + 未保存指示 + 关闭 ----
        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm
            Text {
                text: Shell.settings.labelTitle
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
            }
            Text {
                visible: Shell.settings.dirty
                text: Shell.settings.labelUnsaved
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
            }
            Item { Layout.fillWidth: true }
            FxButton {
                objectName: "settingsCloseButton"
                label: Shell.settings.labelClose
                onActivated: Shell.settings.requestClose()
            }
        }

        // ---- 页签 ----
        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceXs
            NavTab {
                objectName: "settingsTabProfile"
                label: Shell.settings.labelProfile
                selected: Shell.settings.section === 0
                onTriggered: Shell.settings.section = 0
            }
            NavTab {
                objectName: "settingsTabGeneral"
                label: Shell.settings.labelGeneral
                selected: Shell.settings.section === 1
                onTriggered: Shell.settings.section = 1
            }
            NavTab {
                objectName: "settingsTabAppearance"
                label: Shell.settings.labelAppearance
                selected: Shell.settings.section === 2
                onTriggered: Shell.settings.section = 2
            }
            Item { Layout.fillWidth: true }
        }

        // ---- 关闭确认（内联条，不是第二个窗口）----
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 46
            radius: Shell.theme.radiusMd
            visible: Shell.settings.showCloseConfirm
            color: Shell.theme.surfaceAlt
            border.width: 1
            border.color: Shell.theme.accent
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: Shell.theme.spaceMd
                anchors.rightMargin: Shell.theme.spaceXs
                spacing: Shell.theme.spaceXs
                Text {
                    Layout.fillWidth: true
                    text: Shell.settings.labelConfirmClose
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontCaption
                    elide: Text.ElideRight
                }
                PrimaryButton {
                    objectName: "settingsSaveClose"
                    label: Shell.settings.labelSaveAndClose
                    enabled: !Shell.settings.busy
                    onActivated: Shell.settings.saveAllAndClose()
                }
                FxButton {
                    objectName: "settingsDiscard"
                    label: Shell.settings.labelDiscard
                    enabled: !Shell.settings.busy
                    onActivated: Shell.settings.discardAndClose()
                }
                FxButton {
                    objectName: "settingsCancel"
                    label: Shell.settings.labelCancel
                    onActivated: Shell.settings.cancelClose()
                }
            }
        }

        // ---- 错误横幅（M5-c FailureBar：加载失败时带重试）----
        FailureBar {
            visible: Shell.settings.errorText !== ""
            text: Shell.settings.errorText
            actionLabel: Shell.settings.loaded ? "" : Shell.settings.labelRetry
            actionEnabled: !Shell.settings.busy
            onActionTriggered: Shell.settings.reload()
        }

        // ---- 两页 ----
        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: Shell.settings.section

            // ================= 个人主页 =================
            ColumnLayout {
                spacing: Shell.theme.spaceSm

                ScrollView {
                    id: profileScroll
                    ScrollBar.vertical: VScrollBar { }
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        // 宽度必须绑 ScrollView.availableWidth（视口宽）。绑 parent.* 会
                        // 落回子项隐式宽度（约半幅），右侧留白且与底部保存按钮错位。
                        width: profileScroll.availableWidth
                        spacing: Shell.theme.spaceSm

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceLg
                            Rectangle {
                                implicitWidth: 88
                                implicitHeight: 88
                                radius: Shell.theme.radiusLg
                                color: Shell.theme.surfaceAlt
                                border.width: 1
                                border.color: Shell.theme.border
                                clip: true
                                Image {
                                    anchors.fill: parent
                                    source: Shell.settings.avatarUrl
                                    fillMode: Image.PreserveAspectCrop
                                    // 用户挑的是原图，可能 4000×3000。Image.asynchronous
                                    // 默认 false，会在这 88px 的框里同步解一张大图，直接把
                                    // GUI 卡住（AGENTS.md：解码不得阻塞界面）。异步 + 按
                                    // 显示尺寸解码（2× 供高 DPI）。
                                    asynchronous: true
                                    sourceSize.width: 176
                                    sourceSize.height: 176
                                }
                            }
                            ColumnLayout {
                                spacing: Shell.theme.spaceXs
                                Text {
                                    text: Shell.settings.labelAvatar
                                    color: Shell.theme.text
                                    font.pixelSize: Shell.theme.fontBody
                                    font.weight: Font.Medium
                                }
                                RowLayout {
                                    spacing: Shell.theme.spaceXs
                                    FxButton {
                                        label: Shell.settings.labelChooseAvatar
                                        onActivated: avatarDialog.open()
                                    }
                                    FxButton {
                                        label: Shell.settings.labelAvatarClear
                                        onActivated: Shell.settings.clearAvatar()
                                    }
                                }
                                Text {
                                    visible: Shell.settings.avatarError !== ""
                                    text: Shell.settings.avatarError
                                    color: Shell.theme.danger
                                    font.pixelSize: Shell.theme.fontMicro
                                    Layout.maximumWidth: 360
                                    wrapMode: Text.WordWrap
                                }
                            }
                            Item { Layout.fillWidth: true }
                        }

                        Text {
                            text: Shell.settings.labelName
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                            font.weight: Font.Medium
                        }
                        FxTextField {
                            objectName: "settingsProfileName"
                            Layout.fillWidth: true
                            Binding on text {
                                value: Shell.settings.name
                                when: !Shell.settings.dirty
                                restoreMode: Binding.RestoreNone
                            }
                            onTextChanged: Shell.settings.setField("name", text)
                        }
                        Text {
                            visible: Shell.settings.nameError !== ""
                            text: Shell.settings.nameError
                            color: Shell.theme.danger
                            font.pixelSize: Shell.theme.fontMicro
                        }

                        Text {
                            text: Shell.settings.labelBio
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontCaption
                            font.weight: Font.Medium
                        }
                        FxTextField {
                            Layout.fillWidth: true
                            objectName: "settingsProfileBio"
                            Binding on text {
                                value: Shell.settings.bio
                                when: !Shell.settings.dirty
                                restoreMode: Binding.RestoreNone
                            }
                            onTextChanged: Shell.settings.setField("bio", text)
                        }
                        Text {
                            visible: Shell.settings.bioError !== ""
                            text: Shell.settings.bioError
                            color: Shell.theme.danger
                            font.pixelSize: Shell.theme.fontMicro
                        }

                        Text {
                            text: Shell.settings.labelLinks
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontBody
                            font.weight: Font.Medium
                        }
                        SettingsLinkField {
                            label: Shell.settings.labelLinkBilibili
                            fieldText: Shell.settings.linkBilibili
                            fieldObjectName: "settingsLinkBilibili"
                            errorText: Shell.settings.linksError
                            onFieldEdited: function (value) { Shell.settings.setField("bilibili", value) }
                        }
                        SettingsLinkField {
                            label: Shell.settings.labelLinkWtlive
                            fieldText: Shell.settings.linkWtlive
                            fieldObjectName: "settingsLinkWtlive"
                            errorText: Shell.settings.linksError
                            onFieldEdited: function (value) { Shell.settings.setField("wtlive", value) }
                        }
                        SettingsLinkField {
                            label: Shell.settings.labelLinkWtliker
                            fieldText: Shell.settings.linkWtliker
                            fieldObjectName: "settingsLinkWtliker"
                            errorText: Shell.settings.linksError
                            onFieldEdited: function (value) { Shell.settings.setField("wtliker", value) }
                        }
                        SettingsLinkField {
                            label: Shell.settings.labelLinkFans
                            fieldText: Shell.settings.linkFans
                            fieldObjectName: "settingsLinkFans"
                            errorText: Shell.settings.linksError
                            onFieldEdited: function (value) { Shell.settings.setField("fans", value) }
                        }
                        SettingsLinkField {
                            label: Shell.settings.labelLinkContact
                            fieldText: Shell.settings.linkContact
                            fieldObjectName: "settingsLinkContact"
                            errorText: Shell.settings.linksError
                            onFieldEdited: function (value) { Shell.settings.setField("contact", value) }
                        }
                        Item { Layout.fillHeight: true }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    Text {
                        Layout.fillWidth: true
                        text: Shell.settings.statusText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        elide: Text.ElideRight
                    }
                    PrimaryButton {
                        label: Shell.settings.labelSave
                        enabled: Shell.settings.loaded && !Shell.settings.busy
                                 && Shell.settings.dirty
                        onActivated: Shell.settings.saveProfile()
                    }
                }
            }

            // ================= 常规 =================
            ColumnLayout {
                spacing: Shell.theme.spaceSm

                ScrollView {
                    id: generalScroll
                    ScrollBar.vertical: VScrollBar { }
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        // 同 profileScroll：视口宽，不是 parent.*。
                        width: generalScroll.availableWidth
                        spacing: Shell.theme.spaceSm

                        Text {
                            text: Shell.settings.labelProjectParent
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontBody
                            font.weight: Font.Medium
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceXs
                            FxTextField {
                                Layout.fillWidth: true
                                objectName: "settingsProjectParent"
                                Binding on text {
                                    value: Shell.settings.projectParent
                                    when: !Shell.settings.dirty
                                    restoreMode: Binding.RestoreNone
                                }
                                onTextChanged: Shell.settings.setGeneralField("project_parent", text)
                            }
                            FxButton {
                                label: Shell.settings.labelChoose
                                onActivated: parentDialog.open()
                            }
                        }
                        Text {
                            visible: Shell.settings.projectParentError !== ""
                            text: Shell.settings.projectParentError
                            color: Shell.theme.danger
                            font.pixelSize: Shell.theme.fontMicro
                        }
                        Text {
                            text: Shell.settings.labelProjectParentHint
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontMicro
                            wrapMode: Text.WordWrap
                            Layout.fillWidth: true
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceXs
                            Text {
                                text: Shell.settings.labelProjectParentEffective
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                            }
                            Text {
                                Layout.fillWidth: true
                                text: Shell.settings.projectParentEffective
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontMicro
                                elide: Text.ElideMiddle
                            }
                        }

                        Text {
                            text: Shell.settings.labelFmodExecutable
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontBody
                            font.weight: Font.Medium
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceXs
                            FxTextField {
                                Layout.fillWidth: true
                                objectName: "settingsFmodExe"
                                Binding on text {
                                    value: Shell.settings.fmodExecutable
                                    when: !Shell.settings.dirty
                                    restoreMode: Binding.RestoreNone
                                }
                                onTextChanged: Shell.settings.setGeneralField("fmod_executable", text)
                            }
                            FxButton {
                                label: Shell.settings.labelChooseExe
                                onActivated: exeDialog.open()
                            }
                        }
                        Text {
                            visible: Shell.settings.fmodExecutableError !== ""
                            text: Shell.settings.fmodExecutableError
                            color: Shell.theme.danger
                            font.pixelSize: Shell.theme.fontMicro
                        }

                        Text {
                            text: Shell.settings.labelFmodProject
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontBody
                            font.weight: Font.Medium
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceXs
                            FxTextField {
                                Layout.fillWidth: true
                                objectName: "settingsFmodProject"
                                Binding on text {
                                    value: Shell.settings.fmodProject
                                    when: !Shell.settings.dirty
                                    restoreMode: Binding.RestoreNone
                                }
                                onTextChanged: Shell.settings.setGeneralField("fmod_project", text)
                            }
                            FxButton {
                                label: Shell.settings.labelChooseFspro
                                onActivated: fsproDialog.open()
                            }
                        }
                        Text {
                            visible: Shell.settings.fmodProjectError !== ""
                            text: Shell.settings.fmodProjectError
                            color: Shell.theme.danger
                            font.pixelSize: Shell.theme.fontMicro
                        }

                        Text {
                            text: Shell.settings.labelUiLanguage
                            color: Shell.theme.text
                            font.pixelSize: Shell.theme.fontBody
                            font.weight: Font.Medium
                        }
                        FxComboBox {
                            id: languageCombo
                            objectName: "settingsLanguageCombo"
                            Layout.fillWidth: true
                            model: Shell.settings.languageOptions
                            // 同 themeCombo：语言目录未加载时 model 为空，
                            // 越界取值会把 "undefined" 画在触发器上。
                            label: languageCombo.currentIndex >= 0
                                   && languageCombo.currentIndex < languageCombo.model.length
                                   ? languageCombo.model[languageCombo.currentIndex] : ""
                            currentIndex: Shell.settings.languageIndex
                            onActivated: Shell.settings.applyLanguageAt(index)
                        }

                        Text {
                            visible: Shell.settings.generalError !== ""
                            text: Shell.settings.generalError
                            color: Shell.theme.danger
                            font.pixelSize: Shell.theme.fontMicro
                        }
                        Item { Layout.fillHeight: true }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    Text {
                        Layout.fillWidth: true
                        text: Shell.settings.statusText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        elide: Text.ElideRight
                    }
                    PrimaryButton {
                        label: Shell.settings.labelSave
                        enabled: Shell.settings.loaded && !Shell.settings.busy
                                 && Shell.settings.dirty
                        onActivated: Shell.settings.saveGeneral()
                    }
                }
            }

            // ================= 外观（M4.1-A）=================
            // 纯前端偏好：不参与 dirty/服务保存（值即时生效 + QSettings 持久化）。
            // 八行：主题颜色色块 + 7 字段行；主题皮肤下拉挪入本页（规格）。
            ColumnLayout {
                id: appearancePane
                spacing: Shell.theme.spaceSm
                // i18n 投影（具名属性，切语言即时重算）。
                readonly property string themeColorTitle: I18n.appearanceThemeColor
                readonly property string glassHint: I18n.appearanceGlassHint
                readonly property string autosaveHint: I18n.appearanceHintAutosave

                ScrollView {
                    id: appearanceScroll
                    ScrollBar.vertical: VScrollBar { }
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        // 同 profileScroll：视口宽；外观页所有行共用一条左轨（140）。
                        width: appearanceScroll.availableWidth
                        spacing: Shell.theme.spaceSm

                        // ---- 主题皮肤（自常规页挪入）：label + 下拉，与字段行同栅格 ----
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd
                            Text {
                                text: Shell.settings.labelTheme
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                                Layout.preferredWidth: 140
                                elide: Text.ElideRight
                            }
                            FxComboBox {
                                id: themeCombo
                                objectName: "settingsThemeCombo"
                                Layout.fillWidth: true
                                model: Shell.settings.themeOptions
                                // 边界检查不是洁癖：themeLabels 在主题目录读取失败时
                                // 会是空表，index 0 取到 undefined，触发器直接显示
                                // "undefined"（同 FxComboBox 不自带 label 的既有坑）。
                                label: themeCombo.currentIndex >= 0
                                       && themeCombo.currentIndex < Shell.settings.themeLabels.length
                                       ? Shell.settings.themeLabels[themeCombo.currentIndex] : ""
                                Binding on currentIndex {
                                    value: Shell.settings.themeIndex
                                    when: enabled
                                    restoreMode: Binding.RestoreNone
                                }
                                onActivated: Shell.settings.applyThemeAt(index)
                            }
                        }

                        // ---- 主题颜色选择：8 圆色块（7 实 + 1 占位），同左轨 ----
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd
                            Text {
                                text: appearancePane.themeColorTitle
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                                Layout.preferredWidth: 140
                                elide: Text.ElideRight
                            }
                            Row {
                                objectName: "accentDotsRow"
                                Layout.fillWidth: true
                                Layout.alignment: Qt.AlignVCenter
                                spacing: 10
                                Repeater {
                                    model: Shell.appearance.accentDots
                                    delegate: Rectangle {
                                        id: dot
                                        required property int index
                                        required property color dotColor
                                        required property bool selected
                                        required property string label
                                        width: 30
                                        height: 30
                                        radius: 15
                                        // 恒有 1px 描边：最后一档近白色块在浅底上否则不可见。
                                        color: dot.dotColor
                                        border.width: dot.activeFocus ? 2 : 1
                                        border.color: dot.activeFocus
                                                      ? Shell.theme.focusRing
                                                      : Shell.theme.borderStrong
                                        // 键盘可达：Tab 进入色块行，←/→ 换色，空格/回车选中。
                                        activeFocusOnTab: true
                                        Keys.onLeftPressed: Shell.appearance.accentIndex =
                                                            Math.max(0, dot.index - 1)
                                        Keys.onRightPressed: Shell.appearance.accentIndex =
                                                             Math.min(Shell.appearance.accentDots.count - 1,
                                                                      dot.index + 1)
                                        Keys.onSpacePressed: Shell.appearance.accentIndex = dot.index
                                        Keys.onReturnPressed: Shell.appearance.accentIndex = dot.index
                                        Accessible.role: Accessible.RadioButton
                                        Accessible.name: dot.label
                                        Accessible.selected: dot.selected
                                        Rectangle {
                                            // 选中环（HTML 0 0 0 3.5px accent 等效）。
                                            visible: dot.selected
                                            anchors.fill: parent
                                            anchors.margins: -4
                                            radius: 19
                                            color: "transparent"
                                            border.width: 2
                                            border.color: Shell.theme.accent
                                        }
                                        MouseArea {
                                            anchors.fill: parent
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: {
                                                dot.forceActiveFocus()
                                                Shell.appearance.accentIndex = dot.index
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // ---- 7 字段行（label 左 + 值框右）----
                        AppearanceFieldRow {
                            fieldTitle: Shell.appearance.fieldPageTransition
                            fieldIndex: 0
                            options: Shell.appearance.pageTransitionOptions
                            currentValue: Shell.appearance.pageTransition
                            previewable: true
                            onSelected: function (index) {
                                Shell.appearance.pageTransition = index
                            }
                            onPreviewRequested: Shell.appearance.activeField = 0
                        }
                        AppearanceFieldRow {
                            fieldTitle: Shell.appearance.fieldOptionAnimation
                            fieldIndex: 1
                            options: Shell.appearance.optionAnimationOptions
                            currentValue: Shell.appearance.optionAnimation
                            previewable: true
                            onSelected: function (index) {
                                Shell.appearance.optionAnimation = index
                            }
                            onPreviewRequested: Shell.appearance.activeField = 1
                        }
                        AppearanceFieldRow {
                            fieldTitle: Shell.appearance.fieldMainTab
                            fieldIndex: 2
                            options: Shell.appearance.mainTabOptions
                            currentValue: Shell.appearance.mainTab
                            previewable: true
                            onSelected: function (index) {
                                Shell.appearance.mainTab = index
                            }
                            onPreviewRequested: Shell.appearance.activeField = 2
                        }
                        AppearanceFieldRow {
                            fieldTitle: Shell.appearance.fieldButtonFx
                            fieldIndex: 3
                            options: Shell.appearance.buttonFxOptions
                            currentValue: Shell.appearance.buttonFx
                            previewable: true
                            onSelected: function (index) {
                                Shell.appearance.buttonFx = index
                            }
                            onPreviewRequested: Shell.appearance.activeField = 3
                        }
                        AppearanceFieldRow {
                            fieldTitle: Shell.appearance.fieldInnerSwap
                            fieldIndex: 4
                            options: Shell.appearance.innerSwapOptions
                            currentValue: Shell.appearance.innerSwap
                            previewable: true
                            onSelected: function (index) {
                                Shell.appearance.innerSwap = index
                            }
                            onPreviewRequested: Shell.appearance.activeField = 4
                        }
                        AppearanceFieldRow {
                            fieldTitle: Shell.appearance.fieldDropdownFx
                            fieldIndex: 5
                            options: Shell.appearance.dropdownFxOptions
                            currentValue: Shell.appearance.dropdownFx
                            previewable: true
                            onSelected: function (index) {
                                Shell.appearance.dropdownFx = index
                            }
                            onPreviewRequested: Shell.appearance.activeField = 5
                        }
                        // FPS 上限：Qt 6.7 的 QQuickWindow 没有原生限帧接口，
                        // AppearanceController::setFpsCap 只持久化不接线
                        //（源码注释「机制已裁决放弃」）。留着假开关会误导用户，
                        // 先从设置页隐藏；字段与 QSettings 值保留，将来可恢复。
                        AppearanceFieldRow {
                            visible: false
                            fieldTitle: Shell.appearance.fieldFpsCap
                            fieldIndex: 6
                            options: Shell.appearance.fpsCapOptions
                            currentValue: Shell.appearance.fpsCap
                            previewable: false
                            onSelected: function (index) {
                                Shell.appearance.fpsCap = index
                            }
                            onPreviewRequested: Shell.appearance.activeField = 6
                        }

                        // ---- 说明行：与字段列同左轨（不再硬编码 128）----
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd
                            Item { Layout.preferredWidth: 140 }
                            Text {
                                Layout.fillWidth: true
                                text: appearancePane.glassHint
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Shell.theme.spaceMd
                            Item { Layout.preferredWidth: 140 }
                            Text {
                                Layout.fillWidth: true
                                // 外观页没有保存按钮（即时生效），这行解释「为什么不保存」。
                                text: appearancePane.autosaveHint
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                wrapMode: Text.WordWrap
                            }
                        }
                        Item { Layout.fillHeight: true }
                    }
                }
            }
        }
    }

    // ---- 选择弹窗（单实例；开关由 C++ 的 activeField 驱动，不绑 visible）----
    // 绑 `visible: openField >= 0` 是反模式：Popup 内部 close() 会写 visible=false
    // 打断 QML 绑定，于是「关一次就再也打不开」。这里显式 open()/close()。
    AppearancePicker {
        id: appearancePicker
        objectName: "appearancePicker"
        fieldKind: Shell.appearance.activeField
        fieldTitle: Shell.appearance.activeFieldTitle
        currentValue: Shell.appearance.activeFieldValue
        onClosed: Shell.appearance.activeField = -1
        // 形参表写出来：Qt 6 已废弃「向信号处理器注入参数」，不写会每次点击告警。
        onOptionActivated: function (value) {
            Shell.appearance.applyField(Shell.appearance.activeField, value)
        }
    }

    Connections {
        target: Shell.appearance
        function onActiveFieldChanged() {
            if (Shell.appearance.activeField >= 0) appearancePicker.open()
            else appearancePicker.close()
        }
    }
}
