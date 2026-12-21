// 设置覆盖层
import QtQuick
import QtQuick.Window
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import QtQuick.Effects
import Vocalis 1.0

Item {
    id: editor
    objectName: "settingsEditor"
    function text(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    readonly property int pagePadH: 28
    readonly property int pagePadV: 20
    readonly property int navWidth: 196
    readonly property int cardRadius: 12
    readonly property int cardHeaderHeight: 44
    readonly property int rowPadH: 20
    readonly property int rowPadV: 15
    readonly property int labelColumn: 150
    readonly property int controlHeight: 32
    readonly property int controlRadius: 7
    readonly property int footerHeight: 58
    // 工具与组件页沿用既有五页签管理器自身的页头/底栏，不再叠加设置页头与脏条
    readonly property bool chromeVisible: Shell.settings.section !== 3

    readonly property bool ownerVisible: editor.visible && Window.window !== null && Window.window.visible
    readonly property bool creditOpen: credits.item !== null && credits.item.detailVisible
    readonly property bool hasOpenSubdialog: creditOpen || componentsPage.hasOpenSubdialog || Shell.settings.cropVisible || closeConfirm.opened || appearancePicker.opened
    function requestClose() {
        if (creditOpen) { credits.item.closeDetail(); return }
        if (Shell.settings.cropVisible) { Shell.settings.cancelAvatarCrop(); return }
        if (appearancePicker.opened) { appearancePicker.close(); return }
        componentsPage.requestClose()
    }
    readonly property bool componentDebugVisible: ownerVisible && Shell.settings.section === 3
                                                  && componentsPage.managementSection === 2
    onComponentDebugVisibleChanged: Shell.components.setActive(componentDebugVisible)

    FileDialog { id: avatarDialog; title: Shell.settings.labelAvatarChange; nameFilters: [Shell.settings.labelFilterImages]; onAccepted: Shell.settings.beginAvatarCrop(selectedFile) }
    FileDialog { id: exeDialog; title: Shell.settings.labelChooseExe; nameFilters: [Shell.settings.labelFilterExe]; onAccepted: Shell.settings.setGeneralFieldUrl("fmod_executable", selectedFile) }
    FileDialog { id: fsproDialog; title: Shell.settings.labelChooseFspro; nameFilters: [Shell.settings.labelFilterFspro]; onAccepted: Shell.settings.setGeneralFieldUrl("fmod_project", selectedFile) }
    FolderDialog { id: parentDialog; title: Shell.settings.labelChoose; onAccepted: Shell.settings.setGeneralFieldUrl("project_parent", selectedFolder) }

    // 入场
    property real arrival: 1
    property int arrivalDirection: 0
    property int previousSection: Shell.settings.section
    function reveal(direction) {
        if (!Shell.theme.animationsEnabled) { arrival = 1; return }
        pageReveal.stop()
        arrivalDirection = direction
        arrival = 0
        pageReveal.start()
    }
    NumberAnimation {
        id: pageReveal
        target: editor; property: "arrival"; from: 0; to: 1; duration: 470
        easing.type: Easing.Linear
    }

    // 页面脏状态（外观页即时生效并自动保存，没有脏态）
    readonly property bool pageDirty: Shell.settings.section === 0 ? Shell.settings.profileDirty
                                    : Shell.settings.section === 1 ? Shell.settings.generalDirty
                                    : false
    readonly property bool canSavePage: editor.pageDirty && Shell.settings.loaded && !Shell.settings.busy
    function savePage() {
        if (Shell.settings.section === 0) Shell.settings.saveProfile()
        else if (Shell.settings.section === 1) Shell.settings.saveGeneral()
    }
    function cancelPage() {
        if (editor.pageDirty) Shell.settings.discardPage()
        else editor.requestClose()
    }

    // 基础件
    component SLabel: Text {
        Layout.preferredWidth: editor.labelColumn
        Layout.maximumWidth: editor.labelColumn
        Layout.alignment: Qt.AlignTop
        Layout.topMargin: 7
        font.pixelSize: 12
        font.weight: Font.Normal
        color: Shell.theme.textSecondary
        wrapMode: Text.WordWrap
        lineHeight: 1.5
    }
    // 说明行（.st-hint）：10.5px text-3
    component SHint: Text {
        Layout.fillWidth: true
        font.pixelSize: 12
        color: Shell.theme.textDisabled
        wrapMode: Text.WordWrap
        lineHeight: 1.55
    }
    // 字段错误行：保留既有校验反馈，色用主题 danger
    component SError: Text {
        Layout.fillWidth: true
        font.pixelSize: 11
        color: Shell.theme.danger
        wrapMode: Text.WordWrap
    }
    // 文本输入（ input）：32px 白底 + border-strong 描边、r7、12px
    component SField: TextField {
        id: sf
        implicitHeight: editor.controlHeight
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
            radius: editor.controlRadius
            color: Shell.theme.surface
            border.width: 1
            border.color: sf.activeFocus ? Shell.theme.accent : Shell.theme.borderStrong
        }
    }
    // 只读等宽框（.st-ro）：32px、surface-2 底 + 1px 描边、等宽 10.5
    component SReadonly: Rectangle {
        id: ro
        property string value
        implicitHeight: editor.controlHeight
        radius: editor.controlRadius
        color: Shell.theme.surfaceAlt
        border.width: 1
        border.color: Shell.theme.border
        Text {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: 10
            anchors.rightMargin: 10
            text: ro.value
            textFormat: Text.PlainText
            elide: Text.ElideMiddle
            color: Shell.theme.textDisabled
            font.pixelSize: 11
            font.family: "Consolas"
        }
    }
    // 次级/主按钮（ md / md）：30px、padding 0 11、11.5px、r8
    component SButton: Rectangle {
        id: sb
        property string label: ""
        property bool primary: false
        signal activated()
        implicitWidth: sbLabel.implicitWidth + 22
        implicitHeight: 30
        radius: Shell.theme.radiusMd
        opacity: enabled ? 1 : 0.45
        color: !sb.enabled ? Shell.theme.surfaceAlt
             : sb.primary ? (sbHover.hovered || sbPointer.containsPress ? Shell.theme.accentHover : Shell.theme.accent)
             : sbHover.hovered ? Shell.theme.tint : Shell.theme.surface
        border.width: 1
        border.color: !sb.enabled ? Shell.theme.border
                    : sb.primary ? Shell.theme.accent
                    : (sbHover.hovered ? Shell.theme.borderStrong : Shell.theme.borderStrong)
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: sb.label
        HoverHandler { id: sbHover }
        Text {
            id: sbLabel
            anchors.centerIn: parent
            text: sb.label
            textFormat: Text.PlainText
            color: !sb.enabled ? Shell.theme.textDisabled
                 : sb.primary ? Shell.theme.onAccent : Shell.theme.text
            font.pixelSize: 12
            font.weight: Font.DemiBold
        }
        MouseArea {
            id: sbPointer
            anchors.fill: parent
            enabled: sb.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: { sb.forceActiveFocus(); sb.activated() }
        }
        Keys.onPressed: function (event) {
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                sb.activated(); event.accepted = true
            }
        }
    }
    // 根是撑满控件列的 Item，段组本身锚左——否则在只含单个子项的 ColumnLayout 里
    component SSeg: Item {
        id: seg
        property var labels: []
        property int currentIndex: 0
        signal activated(int index)
        readonly property int count: labels.length
        Layout.fillWidth: true
        Layout.alignment: Qt.AlignLeft
        implicitHeight: 30
        Rectangle {
            id: segBox
            x: 0
            width: segRow.implicitWidth + 2
            height: seg.height
            radius: Shell.theme.radiusMd
            color: Shell.theme.surface
            border.width: 1
            border.color: Shell.theme.borderStrong
            Row {
                id: segRow
                x: 1; y: 1
                height: segBox.height - 2
                Repeater {
                    model: seg.labels
                    delegate: Rectangle {
                        id: segCell
                        required property int index
                        required property string modelData
                        readonly property bool on: index === seg.currentIndex
                        width: segCaption.implicitWidth + 28
                        height: segRow.height
                        color: segCell.on ? Shell.theme.surfaceAlt : "transparent"
                        Text {
                            id: segCaption
                            anchors.centerIn: parent
                            text: segCell.modelData
                            textFormat: Text.PlainText
                            color: segCell.on ? Shell.theme.text : Shell.theme.textSecondary
                            font.pixelSize: 12
                            font.weight: segCell.on ? Font.DemiBold : Font.Normal
                        }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: seg.activated(segCell.index)
                        }
                        Rectangle {
                            // 组内分隔线（.st-seg span border-right）：末项无
                            visible: segCell.index < seg.count - 1
                            anchors.right: parent.right
                            anchors.top: parent.top
                            anchors.bottom: parent.bottom
                            width: 1
                            color: Shell.theme.borderStrong
                        }
                    }
                }
            }
        }
    }
    // 左侧导航项（）：36px、r8、12.5px；选中 tint 底 + prim-press 字 + 700
    component NavItem: Rectangle {
        id: nav
        property string label: ""
        property int target: 0
        property string driveName: ""
        objectName: nav.driveName
        Layout.fillWidth: true
        implicitHeight: 36
        radius: Shell.theme.radiusMd
        readonly property bool on: Shell.settings.section === target
        color: nav.on ? Shell.theme.tint : (navHover.hovered ? Shell.theme.surfaceAlt : "transparent")
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: nav.label
        Accessible.onPressAction: Shell.settings.section = nav.target
        HoverHandler { id: navHover }
        Text {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: 12
            anchors.rightMargin: 12
            text: nav.label
            textFormat: Text.PlainText
            color: nav.on ? Shell.theme.accentPressed : Shell.theme.textSecondary
            font.pixelSize: 13
            font.weight: nav.on ? Font.DemiBold : Font.Normal
            elide: Text.ElideRight
        }
        MouseArea {
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            onClicked: { nav.forceActiveFocus(); Shell.settings.section = nav.target }
        }
        Keys.onReturnPressed: Shell.settings.section = nav.target
        Keys.onSpacePressed: Shell.settings.section = nav.target
    }
    // 表单行
    component SRow: Item {
        id: row
        property string label: ""
        property bool showRule: true
        default property alias content: rowControl.data
        Layout.fillWidth: true
        implicitHeight: rowOuter.implicitHeight + 31
        data: [
            RowLayout {
                id: rowOuter
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.topMargin: editor.rowPadV
                anchors.leftMargin: editor.rowPadH
                anchors.rightMargin: editor.rowPadH
                spacing: 16
                SLabel { text: row.label }
                ColumnLayout {
                    id: rowControl
                    Layout.fillWidth: true
                    spacing: 6
                }
            },
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Shell.theme.border
                visible: row.showRule
            }
        ]
    }
    // 卡片头（.st-fhead）：44px、13/700 标题 + 右侧 10.5 说明
    component SCardHead: Item {
        id: head
        property string title: ""
        property string hint: ""
        property string titleObjectName: ""
        Layout.fillWidth: true
        implicitHeight: editor.cardHeaderHeight
        RowLayout {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: editor.rowPadH
            anchors.rightMargin: editor.rowPadH
            spacing: 8
            Text {
                objectName: head.titleObjectName
                text: head.title
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: 13
                font.weight: Font.Bold
            }
            Item { Layout.fillWidth: true }
            Text {
                text: head.hint
                textFormat: Text.PlainText
                visible: text !== ""
                color: Shell.theme.textDisabled
                font.pixelSize: 12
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
    // 单张表单卡
    component SFormCard: Rectangle {
        id: card
        property string title: ""
        property string headHint: ""
        property string titleObjectName: ""
        default property alias content: cardScrollColumn.data
        Layout.fillWidth: true
        Layout.fillHeight: true
        radius: editor.cardRadius
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border
        data: [
            ColumnLayout {
                anchors.fill: parent
                spacing: 0
                SCardHead {
                    Layout.fillWidth: true
                    title: card.title
                    hint: card.headHint
                    titleObjectName: card.titleObjectName
                }
                ScrollView {
                    id: cardScroll
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    contentWidth: availableWidth
                    clip: true
                    ScrollBar.vertical: VScrollBar { }
                    ColumnLayout {
                        id: cardScrollColumn
                        width: cardScroll.availableWidth
                        spacing: 0
                    }
                }
            }
        ]
    }
    // 头像（.st-avatar）：72px 圆形，加载占位/人形剪影
    component SAvatar: Item {
        id: avatar
        property url source
        width: 72
        height: 72
        Canvas {
            id: avatarCanvas
            anchors.fill: parent
            property url avatarSource: avatar.source
            property string loadedSource: ""
            onAvatarSourceChanged: {
                if (loadedSource !== "") unloadImage(loadedSource)
                loadedSource = avatarSource.toString()
                if (loadedSource !== "") loadImage(loadedSource)
                requestPaint()
            }
            onImageLoaded: requestPaint()
            Component.onCompleted: { loadedSource = avatarSource.toString(); if (loadedSource !== "") loadImage(loadedSource); requestPaint() }
            onPaint: {
                const context = getContext("2d")
                context.clearRect(0, 0, width, height)
                context.save()
                context.beginPath(); context.arc(width / 2, height / 2, width / 2 - 1, 0, Math.PI * 2); context.clip()
                context.fillStyle = Shell.theme.surfaceAlt; context.fillRect(0, 0, width, height)
                if (loadedSource !== "" && isImageLoaded(loadedSource)) context.drawImage(loadedSource, 0, 0, width, height)
                else {
                    context.fillStyle = Shell.theme.textSecondary
                    context.beginPath(); context.arc(width / 2, 25, 10, 0, Math.PI * 2); context.fill()
                    context.beginPath(); context.arc(width / 2, 65, 23, Math.PI, 0); context.lineTo(width / 2 + 23, height); context.lineTo(width / 2 - 23, height); context.closePath(); context.fill()
                }
                context.restore()
                context.strokeStyle = Shell.theme.border; context.lineWidth = 1
                context.beginPath(); context.arc(width / 2, height / 2, width / 2 - 1, 0, Math.PI * 2); context.stroke()
            }
        }
    }

    // 页面底色：稿 .main 之外是 palette.bg（#FAF9F6），白卡才浮起来
    layer.enabled: credits.item !== null && credits.item.cardVisible
    layer.smooth: true
    layer.textureSize: editor.layer.enabled && GraphicsInfo.api === GraphicsInfo.Software
                       ? Qt.size(Math.max(1, width / 5), Math.max(1, height / 5)) : Qt.size(0, 0)
    layer.effect: GraphicsInfo.api === GraphicsInfo.Software ? null : creditBlur
    Component { id: creditBlur; MultiEffect { blurEnabled: true; blurMax: 14; blur: 0.5 } }
    Rectangle { anchors.fill: parent; color: Shell.theme.bg }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: editor.pagePadH
        anchors.rightMargin: editor.pagePadH
        anchors.topMargin: editor.pagePadV
        spacing: 0

        // 页头：h1「设置」+ 右上关闭
        ColumnLayout {
            Layout.fillWidth: true
            visible: editor.chromeVisible
            spacing: 0
            RowLayout {
                Layout.fillWidth: true
                Layout.bottomMargin: 13
                spacing: 12
                Text {
                    objectName: "settingsTitle"
                    text: Shell.settings.labelTitle
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontTitle
                    font.weight: Font.Bold
                }
                Item { Layout.fillWidth: true }
                SButton {
                    objectName: "settingsCloseButton"
                    label: Shell.settings.labelClose
                    onActivated: editor.requestClose()
                }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
        }

        // 主体：196px 导航 + 内容
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.topMargin: visible ? 16 : 0
            spacing: 14
            visible: editor.chromeVisible || Shell.settings.section === 3

            Rectangle {
                objectName: "settingsNav"
                Layout.preferredWidth: editor.navWidth
                Layout.fillHeight: true
                radius: editor.cardRadius
                color: Shell.theme.surface
                border.width: 1
                border.color: Shell.theme.border
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 8
                    spacing: 2
                    NavItem { label: Shell.settings.labelProfile; target: 0; driveName: "settingsTabProfile" }
                    NavItem { label: Shell.settings.labelGeneral; target: 1; driveName: "settingsTabGeneral" }
                    NavItem { label: editor.text("settings.tools_components"); target: 3; driveName: "settingsTabComponents" }
                    NavItem { label: Shell.settings.labelAppearance; target: 2; driveName: "settingsTabAppearance" }
                    NavItem { label: editor.text("about.tab"); target: 4; driveName: "settingsTabAbout" }
                    Item { Layout.fillHeight: true }
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 0
                FailureBar {
                    Layout.fillWidth: true
                    Layout.margins: 10
                    visible: Shell.settings.errorText !== ""
                    text: Shell.settings.errorText
                    actionLabel: Shell.settings.loaded ? "" : Shell.settings.labelRetry
                    actionEnabled: !Shell.settings.busy
                    onActionTriggered: Shell.settings.reload()
                }
                StackLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    enabled: Shell.settings.loaded && !Shell.settings.busy
                    currentIndex: Shell.settings.section
                    opacity: 0.35 + 0.65 * editor.arrival
                    transform: Translate { x: (1 - editor.arrival) * editor.arrivalDirection * 14 }

                    // 个人主页
                    SFormCard {
                        title: Shell.settings.labelProfile
                        titleObjectName: "settingsProfileTitle"
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 0
                            SRow {
                                label: Shell.settings.labelAvatar
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 16
                                    SAvatar { source: Shell.settings.avatarUrl }
                                    ColumnLayout {
                                        spacing: 8
                                        SButton {
                                            label: Shell.settings.labelAvatarChange
                                            enabled: !Shell.settings.busy && !Shell.settings.cropBusy
                                            onActivated: avatarDialog.open()
                                        }
                                        SButton {
                                            label: Shell.settings.labelAvatarClear
                                            enabled: !Shell.settings.busy && !Shell.settings.cropBusy
                                                        && Shell.settings.avatarUrl.toString() !== ""
                                            onActivated: Shell.settings.clearAvatar()
                                        }
                                    }
                                    Item { Layout.fillWidth: true }
                                }
                                SHint { text: Shell.settings.labelFilterImages }
                                SError { visible: Shell.settings.avatarError !== ""; text: Shell.settings.avatarError }
                            }
                            SRow {
                                label: Shell.settings.labelName
                                SField {
                                    objectName: "settingsProfileName"
                                    Layout.fillWidth: true
                                    Binding on text {
                                        value: Shell.settings.name
                                        restoreMode: Binding.RestoreNone
                                    }
                                    onTextEdited: Shell.settings.setField("name", text)
                                }
                                SError { visible: Shell.settings.nameError !== ""; text: Shell.settings.nameError }
                            }
                            SRow {
                                label: Shell.settings.labelBio
                                TextArea {
                                    objectName: "settingsProfileBio"
                                    Layout.fillWidth: true
                                    implicitHeight: 74
                                    topPadding: 8
                                    bottomPadding: 8
                                    leftPadding: 10
                                    rightPadding: 10
                                    wrapMode: TextArea.WordWrap
                                    font.pixelSize: 12
                                    color: Shell.theme.text
                                    placeholderTextColor: Shell.theme.textDisabled
                                    selectByMouse: true
                                    background: Rectangle {
                                        radius: editor.controlRadius
                                        color: Shell.theme.surface
                                        border.width: 1
                                        border.color: activeFocus ? Shell.theme.accent : Shell.theme.borderStrong
                                    }
                                    Binding on text {
                                        value: Shell.settings.bio
                                        restoreMode: Binding.RestoreNone
                                    }
                                    onTextChanged: if (activeFocus) Shell.settings.setField("bio", text)
                                }
                                SError { visible: Shell.settings.bioError !== ""; text: Shell.settings.bioError }
                            }
                            SRow {
                                label: Shell.settings.labelLinks
                                showRule: true
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 6
                                    SField {
                                        objectName: "settingsLinkBilibili"
                                        Layout.fillWidth: true
                                        placeholderText: Shell.settings.labelLinkBilibili
                                        Binding on text { value: Shell.settings.linkBilibili; restoreMode: Binding.RestoreNone }
                                        onTextEdited: Shell.settings.setField("bilibili", text)
                                    }
                                    SField {
                                        objectName: "settingsLinkWtlive"
                                        Layout.fillWidth: true
                                        placeholderText: Shell.settings.labelLinkWtlive
                                        Binding on text { value: Shell.settings.linkWtlive; restoreMode: Binding.RestoreNone }
                                        onTextEdited: Shell.settings.setField("wtlive", text)
                                    }
                                    SField {
                                        objectName: "settingsLinkWtliker"
                                        Layout.fillWidth: true
                                        placeholderText: Shell.settings.labelLinkWtliker
                                        Binding on text { value: Shell.settings.linkWtliker; restoreMode: Binding.RestoreNone }
                                        onTextEdited: Shell.settings.setField("wtliker", text)
                                    }
                                    SField {
                                        objectName: "settingsLinkFans"
                                        Layout.fillWidth: true
                                        placeholderText: Shell.settings.labelLinkFans
                                        Binding on text { value: Shell.settings.linkFans; restoreMode: Binding.RestoreNone }
                                        onTextEdited: Shell.settings.setField("fans", text)
                                    }
                                    SField {
                                        objectName: "settingsLinkContact"
                                        Layout.fillWidth: true
                                        placeholderText: Shell.settings.labelLinkContact
                                        Binding on text { value: Shell.settings.linkContact; restoreMode: Binding.RestoreNone }
                                        onTextEdited: Shell.settings.setField("contact", text)
                                    }
                                    SError { visible: Shell.settings.linksError !== ""; text: Shell.settings.linksError }
                                }
                            }
                        }
                    }

                    // 常规
                    SFormCard {
                        title: Shell.settings.labelGeneral
                        titleObjectName: "settingsGeneralTitle"
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 0
                            SRow {
                                label: qsTr("测试版更新")
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    SButton {
                                        objectName: "settingsCheckUpdate"
                                        label: qsTr("检查更新")
                                        enabled: Shell.settings.updates.configured && !Shell.settings.updates.checking
                                        onActivated: Shell.settings.updates.check()
                                    }
                                    SButton {
                                        objectName: "settingsUpdateNotes"
                                        label: qsTr("查看版本说明")
                                        visible: Shell.settings.updates.available
                                        primary: true
                                        onActivated: Shell.settings.updates.openNotes()
                                    }
                                    SHint {
                                        visible: Shell.settings.updates.build !== ""
                                        text: qsTr("当前构建 %1").arg(Shell.settings.updates.build)
                                    }
                                }
                                SHint {
                                    objectName: "settingsUpdateStatus"
                                    color: Shell.theme.textSecondary
                                    text: Shell.settings.updates.status
                                }
                            }
                            SRow {
                                label: Shell.settings.labelProjectParent
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    SField {
                                        objectName: "settingsProjectParent"
                                        Layout.fillWidth: true
                                        Binding on text { value: Shell.settings.projectParent; restoreMode: Binding.RestoreNone }
                                        onTextEdited: Shell.settings.setGeneralField("project_parent", text)
                                    }
                                    SButton {
                                        label: Shell.settings.labelChoose
                                        onActivated: parentDialog.open()
                                    }
                                }
                                SHint { text: Shell.settings.labelProjectParentHint }
                                SError { visible: Shell.settings.projectParentError !== ""; text: Shell.settings.projectParentError }
                            }
                            SRow {
                                label: Shell.settings.labelProjectParentEffective
                                SReadonly { Layout.fillWidth: true; value: Shell.settings.projectParentEffective }
                            }
                            SRow {
                                label: Shell.settings.labelFmodExecutable
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    SField {
                                        objectName: "settingsFmodExe"
                                        Layout.fillWidth: true
                                        Binding on text { value: Shell.settings.fmodExecutable; restoreMode: Binding.RestoreNone }
                                        onTextEdited: Shell.settings.setGeneralField("fmod_executable", text)
                                    }
                                    SButton {
                                        label: Shell.settings.labelChooseExe
                                        onActivated: exeDialog.open()
                                    }
                                }
                                SHint { text: Shell.settings.labelFilterExe }
                                SError { visible: Shell.settings.fmodExecutableError !== ""; text: Shell.settings.fmodExecutableError }
                            }
                            SRow {
                                label: Shell.settings.labelFmodProject
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    SField {
                                        objectName: "settingsFmodProject"
                                        Layout.fillWidth: true
                                        Binding on text { value: Shell.settings.fmodProject; restoreMode: Binding.RestoreNone }
                                        onTextEdited: Shell.settings.setGeneralField("fmod_project", text)
                                    }
                                    SButton {
                                        label: Shell.settings.labelChooseFspro
                                        onActivated: fsproDialog.open()
                                    }
                                }
                                SHint { text: Shell.settings.labelFilterFspro }
                                SError { visible: Shell.settings.fmodProjectError !== ""; text: Shell.settings.fmodProjectError }
                            }
                            SRow {
                                label: Shell.settings.labelUiLanguage
                                SSeg {
                                    objectName: "settingsLanguageSeg"
                                    labels: [editor.text("settings.lang_zh"), editor.text("settings.lang_en"), editor.text("settings.lang_ja")]
                                    currentIndex: Shell.settings.languageIndex
                                    onActivated: function (index) { Shell.settings.applyLanguageAt(index) }
                                }
                                SHint { text: Shell.settings.labelUiLanguage }
                                SError { visible: Shell.settings.generalError !== ""; text: Shell.settings.generalError }
                            }
                        }
                    }

                    // 外观（即时生效 + 自动保存）
                    SFormCard {
                        title: Shell.settings.labelAppearance
                        titleObjectName: "settingsAppearanceTitle"
                        headHint: I18n.appearanceHintAutosave
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 0
                            // 主题颜色选择（.st-acc）：8 个「14px 圆点 + 名称」胶囊
                            SRow {
                                label: I18n.appearanceThemeColor
                                Flow {
                                    objectName: "accentDotsRow"
                                    Layout.fillWidth: true
                                    spacing: 10
                                    Repeater {
                                        model: Shell.appearance.accentDots
                                        delegate: Rectangle {
                                            id: accentChip
                                            required property int index
                                            required property color dotColor
                                            required property bool selected
                                            required property string label
                                            width: accentCaption.implicitWidth + 42
                                            height: editor.controlHeight
                                            radius: Shell.theme.radiusMd
                                            color: Shell.theme.surface
                                            border.width: 1
                                            border.color: accentChip.selected ? Shell.theme.textSecondary
                                                        : (accentHover.hovered ? Shell.theme.borderStrong : Shell.theme.border)
                                            activeFocusOnTab: true
                                            Accessible.role: Accessible.RadioButton
                                            Accessible.name: accentChip.label
                                            Accessible.selected: accentChip.selected
                                            HoverHandler { id: accentHover }
                                            Rectangle {
                                                id: accentDot
                                                anchors.left: parent.left
                                                anchors.leftMargin: 10
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: 14
                                                height: 14
                                                radius: 7
                                                color: accentChip.dotColor
                                                border.width: 1
                                                border.color: Shell.theme.borderStrong
                                            }
                                            Text {
                                                id: accentCaption
                                                anchors.left: accentDot.right
                                                anchors.leftMargin: 8
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: accentChip.label
                                                textFormat: Text.PlainText
                                                color: Shell.theme.text
                                                font.pixelSize: 12
                                                font.weight: accentChip.selected ? Font.DemiBold : Font.Normal
                                            }
                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: { accentChip.forceActiveFocus(); Shell.appearance.accentIndex = accentChip.index }
                                            }
                                            Keys.onLeftPressed: Shell.appearance.accentIndex = Math.max(0, accentChip.index - 1)
                                            Keys.onRightPressed: Shell.appearance.accentIndex = Math.min(Shell.appearance.accentDots.count - 1, accentChip.index + 1)
                                            Keys.onSpacePressed: Shell.appearance.accentIndex = accentChip.index
                                            Keys.onReturnPressed: Shell.appearance.accentIndex = accentChip.index
                                        }
                                    }
                                }
                                SHint { text: I18n.appearanceGlassHint }
                            }
                            SRow {
                                label: Shell.appearance.fieldPageTransition
                                SSeg {
                                    objectName: "appearanceValueBoxPageTransition"
                                    labels: Shell.appearance.pageTransitionOptions ? Shell.appearance.pageTransitionOptions.labels : []
                                    currentIndex: Shell.appearance.pageTransition
                                    onActivated: function (index) { Shell.appearance.pageTransition = index }
                                }
                            }
                            SRow {
                                label: Shell.appearance.fieldOptionAnimation
                                SSeg {
                                    labels: Shell.appearance.optionAnimationOptions ? Shell.appearance.optionAnimationOptions.labels : []
                                    currentIndex: Shell.appearance.optionAnimation
                                    onActivated: function (index) { Shell.appearance.optionAnimation = index }
                                }
                            }
                            SRow {
                                label: Shell.appearance.fieldMainTab
                                SSeg {
                                    labels: Shell.appearance.mainTabOptions ? Shell.appearance.mainTabOptions.labels : []
                                    currentIndex: Shell.appearance.mainTab
                                    onActivated: function (index) { Shell.appearance.mainTab = index }
                                }
                            }
                            SRow {
                                label: Shell.appearance.fieldButtonFx
                                SSeg {
                                    labels: Shell.appearance.buttonFxOptions ? Shell.appearance.buttonFxOptions.labels : []
                                    currentIndex: Shell.appearance.buttonFx
                                    onActivated: function (index) { Shell.appearance.buttonFx = index }
                                }
                            }
                            SRow {
                                label: Shell.appearance.fieldInnerSwap
                                SSeg {
                                    labels: Shell.appearance.innerSwapOptions ? Shell.appearance.innerSwapOptions.labels : []
                                    currentIndex: Shell.appearance.innerSwap
                                    onActivated: function (index) { Shell.appearance.innerSwap = index }
                                }
                            }
                            SRow {
                                label: Shell.appearance.fieldDropdownFx
                                SSeg {
                                    labels: Shell.appearance.dropdownFxOptions ? Shell.appearance.dropdownFxOptions.labels : []
                                    currentIndex: Shell.appearance.dropdownFx
                                    onActivated: function (index) { Shell.appearance.dropdownFx = index }
                                }
                            }
                            // 帧数控制：稿第 8 行。设置只持久化上限偏好，不另外接线限帧
                            SRow {
                                label: Shell.appearance.fieldFpsCap
                                SSeg {
                                    objectName: "appearanceFpsSeg"
                                    labels: Shell.appearance.fpsCapOptions ? Shell.appearance.fpsCapOptions.labels : []
                                    currentIndex: Shell.appearance.fpsCap
                                    onActivated: function (index) { Shell.appearance.fpsCap = index }
                                }
                            }
                            // 主题皮肤（壳层皮肤选单）：稿无此控件，但它是现有可换肤入口，放在行之后，不打断稿内行序
                            SRow {
                                label: Shell.settings.labelTheme
                                Item {
                                    Layout.fillWidth: true
                                    implicitHeight: editor.controlHeight
                                    FxComboBox {
                                        id: themeCombo
                                        objectName: "settingsThemeCombo"
                                        anchors.left: parent.left
                                        width: 260
                                        height: editor.controlHeight
                                        model: Shell.settings.themeOptions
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
                            }
                        }
                    }

                    // 工具与组件（既有五页签管理器）
                    SettingsComponentsPage {
                        id: componentsPage
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        onCloseRequested: Shell.settings.requestClose()
                    }
                    Loader {
                        id: credits
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumWidth: 0
                        Layout.minimumHeight: 0
                        active: editor.ownerVisible && Shell.settings.section === 4
                        sourceComponent: SettingsCredits {}
                    }
                }
            }
        }

        // 底部固定条：脏提示 + 取消/保存
        RowLayout {
            id: footer
            Layout.fillWidth: true
            Layout.topMargin: 12
            Layout.bottomMargin: 16
            visible: editor.chromeVisible && Shell.settings.section !== 4
            spacing: 10
            Text {
                Layout.fillWidth: true
                text: editor.pageDirty ? Shell.settings.labelUnsaved
                      : (Shell.settings.statusText !== "" ? Shell.settings.statusText : "")
                textFormat: Text.PlainText
                color: editor.pageDirty ? Shell.theme.textSecondary : Shell.theme.textDisabled
                font.pixelSize: 12
                elide: Text.ElideRight
            }
            SButton {
                objectName: "settingsFooterCancel"
                label: Shell.settings.labelCancel
                enabled: Shell.settings.loaded && !Shell.settings.busy
                onActivated: editor.cancelPage()
            }
            SButton {
                objectName: "settingsFooterSave"
                label: Shell.settings.labelSave
                primary: true
                enabled: editor.canSavePage
                onActivated: editor.savePage()
            }
        }
    }

    AvatarCropDialog { }
    Popup {
        id: closeConfirm
        anchors.centerIn: Overlay.overlay
        width: Math.min(540, editor.width - 32)
        modal: true; dim: true; focus: true
        closePolicy: Popup.CloseOnEscape
        onClosed: Shell.settings.cancelClose()
        background: Rectangle { color: Shell.theme.surface; radius: Shell.theme.radiusLg; border.color: Shell.theme.border; border.width: 1 }
        contentItem: ColumnLayout {
            spacing: 16
            Text { Layout.fillWidth: true; text: Shell.settings.labelConfirmClose; wrapMode: Text.Wrap; color: Shell.theme.text; font.pixelSize: 16 }
            Flow {
                Layout.fillWidth: true; spacing: 8
                PrimaryButton { objectName: "settingsSaveClose"; label: Shell.settings.labelSaveAndClose; enabled: !Shell.settings.busy; onActivated: Shell.settings.saveAllAndClose() }
                FxButton { objectName: "settingsDiscard"; label: Shell.settings.labelDiscard; enabled: !Shell.settings.busy; onActivated: Shell.settings.discardAndClose() }
                FxButton { objectName: "settingsCancel"; label: Shell.settings.labelCancel; onActivated: Shell.settings.cancelClose() }
            }
        }
    }
    Connections {
        target: Shell.settings
        function onCloseConfirmChanged() { if (Shell.settings.showCloseConfirm) closeConfirm.open(); else closeConfirm.close() }
        function onSectionChanged() {
            const visualOrder = [1, 0, 3, 2, 4]
            const next = Shell.settings.section
            if (editor.ownerVisible) editor.reveal(visualOrder.indexOf(next) > visualOrder.indexOf(editor.previousSection) ? 1 : -1)
            editor.previousSection = next
        }
    }
    AppearancePicker {
        id: appearancePicker
        objectName: "appearancePicker"
        fieldKind: Shell.appearance.activeField
        fieldTitle: Shell.appearance.activeFieldTitle
        currentValue: Shell.appearance.activeFieldValue
        onClosed: Shell.appearance.activeField = -1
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
