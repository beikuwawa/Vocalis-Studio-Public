// 首页（M3，自 Home.qml 拆分）：最近项目列表 + 打开项目。
// 与 M1 版行为一致，只把数据源从上下文属性改成 `Shell.client`（精确类型单例）。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Window
// qmllint disable import
// Qt 6.7.3 的 qmltypes 把 FolderDialog 等同时登记在 QtQuick.Dialogs 与
// QtQuick.Controls（Qt 侧重复登记），qmllint 对本行报 ambiguous type；运行时无碍。
import QtQuick.Dialogs
// qmllint enable import
import Vocalis 1.0

Item {
    id: page
    objectName: "homePage"
    property real entranceProgress: 1
    readonly property rect projectEntryBounds: {
        const p = projectEntry.mapToItem(page, projectEntry.faceBounds.x, projectEntry.faceBounds.y)
        return Qt.rect(p.x, p.y, projectEntry.faceBounds.width, projectEntry.faceBounds.height)
    }
    function toolsEntryBounds() { return toolsEntry.faceRectIn(page) }
    signal workspaceEntryActivated(rect bounds)
    signal settingsEntryActivated(Item entry)
    function openSettings(entry, section) {
        Shell.settings.section = section
        settingsEntryActivated(entry)
        Shell.openSettings()
    }
    readonly property bool completionVisible: visible && Window.window !== null && Window.window.visible
    onCompletionVisibleChanged: {
        if (completionVisible) Shell.client.watchRecentCompletion("home", 5)
        else Shell.client.stopRecentCompletion("home")
    }
    Component.onDestruction: Shell.client.stopRecentCompletion("home")

    // 新建面板与「删除确认」都在页内：不弹原生对话框，确认步骤由条内两块组成。
    property bool createOpen: false
    property string pendingPath: ""
    property string pendingId: ""
    property string pendingName: ""
    // 新建面板尚未提交的封面选择（url，空=不带封面）；解码与落盘在服务侧。
    property url createCover: ""
    // 「换封面」的目标项目：FileDialog 是页内共享的一个，选中后写给谁靠这条决定。
    property string coverTarget: ""
    // 没上传封面的项目用随包默认图兜底（应用级资源，不复制进每个项目：
    // 换默认图时所有兜底项目跟着变，也不占项目体积）。
    readonly property url defaultCoverUrl: "qrc:/assets/default-cover.png"
    // 组合框显示本地化标签，提交的是稳定键（索引对齐）。
    readonly property var categoryKeys: ["air", "land", "air"]
    readonly property var workflowKeys: ["gsv", "gsv", "tools"]
    readonly property var languageKeys: ["zh", "ja", "en"]
    readonly property var categoryLabels: [
        I18n.language !== "" ? I18n.text("home.category_air") : "",
        I18n.language !== "" ? I18n.text("home.category_land") : "",
        I18n.language !== "" ? I18n.text("home.category_tool") : ""
    ]
    readonly property var languageLabels: [
        I18n.language !== "" ? I18n.text("author.lang.zh") : "",
        I18n.language !== "" ? I18n.text("author.lang.ja") : "",
        I18n.language !== "" ? I18n.text("author.lang.en") : ""
    ]
    readonly property var lyricsLabels: [
        I18n.language !== "" ? I18n.text("home.lyrics_later") : ""
    ]
    // 与 lyricsLabels 索引对齐的稳定键：提交必须读它，不能写死 "later"，
    // 否则这一行下拉只是装饰。
    readonly property var lyricsKeys: ["later"]


    // 每次展开新建面板都从「无封面」开始：上一次没提交的挑选不能变成一张看不见
    // 却会被带进新项目的封面（输入框文字会留着，但那是可见的）。
    onCreateOpenChanged: {
        if (!page.createOpen) return
        page.createCover = ""
        // 2026-11-04：这两个 timer/函数写了好久，但全文件没有一处 start()——
        // 「面板展开后把它自己送到视口内」从来没执行过。默认分类（空战）面板矮，
        // 按钮本来就在视口里，所以一直没暴露；选「陆战」会多出一行台词表，
        // 底部的「创建」被挤出视口，点不到。
        createScrollTimer.restart()
    }

    // 分类切换会改变面板高度（陆战多一行台词表），同样要重新送进视口。
    Connections {
        target: categoryCombo
        function onCurrentIndexChanged() {
            if (page.createOpen) createScrollTimer.restart()
        }
    }

    // 面板展开后把它自己送到视口内：主操作「创建」不能被底部状态栏压住。
    // 必须等布局算出新高度再写 contentY——同帧赋值读到的还是旧 contentHeight
    // （那一刻面板尚未参与布局），callLater 也早于第二轮布局，所以留一拍。
    function scrollCreateIntoView() {
        if (!page.createOpen) return
        // 只读有类型的量（pageBody.implicitHeight / availableHeight）：
        // contentItem 在 qmllint 眼里只是 QQuickItem，读它的 contentHeight/height
        // 会报 missing-property 并打断 qml_lint 门；写 contentY 不报。
        homeScroll.contentItem.contentY = Math.max(
                    0, pageBody.implicitHeight - homeScroll.availableHeight)
    }

    Timer {
        id: createScrollTimer
        interval: 60
        onTriggered: page.scrollCreateIntoView()
    }

    Component.onCompleted: {
        // 个人资料预览要真实数据：设置快照原本只在覆盖层打开时拉，这里补一次。
        Shell.settings.reload()
        // 组件区读的是设置域同一个只读投影 components.overview：与「工具包管理」无关，不新增接口
        if (!Shell.components.loaded && !Shell.components.busy) Shell.components.reload()
        if (page.completionVisible) Shell.client.watchRecentCompletion("home", 5)
        // 「继续 / 开始」先后随最近项目数量切换
        page.syncSectionOrder()
    }

    // 首页可能在 IPC 就绪前完成构造：连上后再补拉一次组件概览（只读投影）
    Connections {
        target: Shell.client
        function onStateChanged() {
            if (Shell.client.state === "ready" && !Shell.components.loaded
                    && !Shell.components.busy) {
                Shell.components.reload()
            }
        }
    }

    // 「继续 / 开始」两块的先后由最近项目数量决定
    readonly property bool hasRecentProjects: Shell.client.recentModel.count > 0

    // 两块内容各只定义一份（业务绑定不复制）；这里只重挂 parent，ColumnLayout 在子项增删时重新排版
    function syncSectionOrder() {
        if (!sectionsHost || !recentSectionBlock || !startsSectionBlock) return
        const first = page.hasRecentProjects ? recentSectionBlock : startsSectionBlock
        const second = page.hasRecentProjects ? startsSectionBlock : recentSectionBlock
        const kids = sectionsHost.children
        if (kids.length === 2 && kids[0] === first && kids[1] === second) return
        recentSectionBlock.parent = null
        startsSectionBlock.parent = null
        first.parent = sectionsHost
        second.parent = sectionsHost
    }

    Connections {
        target: Shell.client.recentModel
        function onCountChanged() { page.syncSectionOrder() }
    }

    FolderDialog {
        id: folderDialog
        title: I18n.homePickFolder
        onAccepted: Shell.client.openLocalFolder(selectedFolder)
    }

    FolderDialog {
        id: parentDialog
        title: I18n.language !== "" ? I18n.text("home.pick_parent") : ""
        // 写回可见的父目录输入框：提交读的就是这一格。原先赋给一个从未声明也
        // 从未被读的 page.createParent，选完目录静默丢失，用户以为已经选上了。
        onAccepted: parentField.text = Shell.localPath(selectedFolder)
    }

    FileDialog {
        id: coverDialog
        title: I18n.language !== "" ? I18n.text("home.cover_pick") : ""
        // 过滤器不能是空串（空过滤器在原生对话框里会把文件全遮住，而且服务端白名单
        // 就是 png/jpg/jpeg/webp 这一条）：取设置侧已解析好的 C++ 标签，与头像选择器
        // 同一个口径，目录未加载时也不会退化成 ""。
        nameFilters: [Shell.settings.labelFilterImages]
        onAccepted: page.createCover = selectedFile
    }

    FileDialog {
        id: coverEditDialog
        title: I18n.language !== "" ? I18n.text("home.cover_change") : ""
        nameFilters: [Shell.settings.labelFilterImages]
        // 目标项目由格子的「换封面」写入；服务侧归一化后替换项目内封面并刷列表。
        onAccepted: Shell.client.setProjectCover(page.coverTarget, selectedFile)
    }

    // 入口卡：标签 + 标题 + 一句说明 + 流程链 + 行动
    component HomeEntry: Item {
        id: entry
        property string tag: ""
        property string title: ""
        property string description: ""
        property string cta: ""
        property var flow: []
        property real arrivalOffset: 0
        property bool cardEnabled: true
        readonly property real arrival: Math.max(0, Math.min(1,
                (page.entranceProgress - arrivalOffset) / (1 - arrivalOffset)))
        readonly property rect faceBounds: Qt.rect(face.x, face.y, face.width, face.height)
        function faceRectIn(target) {
            return face.mapToItem(target, Qt.rect(0, 0, face.width, face.height))
        }
        signal activated()
        opacity: arrival
        transform: Translate { y: 12 * (1 - entry.arrival) }
        activeFocusOnTab: cardEnabled
        Accessible.role: Accessible.Button
        Accessible.name: title
        Accessible.description: description
        Keys.onPressed: function(event) {
            if (entry.cardEnabled && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                                      || event.key === Qt.Key_Space)) {
                entry.activated()
                event.accepted = true
            }
        }

        Rectangle {
            id: face
            width: entry.width
            height: entry.height
            radius: Shell.theme.radiusLg
            color: Shell.theme.surface
            border.width: entry.activeFocus ? 2 : 1
            border.color: entry.activeFocus ? Shell.theme.accent
                          : entryMouse.containsMouse ? Shell.theme.borderStrong : Shell.theme.border
            Behavior on border.color {
                ColorAnimation { duration: Shell.theme.animationsEnabled ? 120 : 0 }
            }
            transform: Translate {
                y: entryMouse.containsMouse && Shell.theme.animationsEnabled ? -1 : 0
                Behavior on y {
                    NumberAnimation { duration: Shell.theme.animationsEnabled ? 150 : 0; easing.type: Easing.OutCubic }
                }
            }

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 18
                spacing: 11

                // `.start .th{display:flex;align-items:center;gap:8px}`
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Rectangle {
                        // {padding:2px 6px;border:1px
                        Layout.preferredHeight: tagText.implicitHeight + 6
                        Layout.preferredWidth: tagText.implicitWidth + 14
                        radius: 4
                        color: Shell.theme.surfaceAlt
                        border.width: 1
                        border.color: Shell.theme.borderStrong
                        Text {
                            id: tagText
                            anchors.centerIn: parent
                            text: entry.tag
                            color: Shell.theme.textSecondary
                            font.pixelSize: 9
                            font.family: "Consolas"
                            font.weight: Font.Bold
                            font.letterSpacing: 1.0
                            height: 13.5
                            verticalAlignment: Text.AlignVCenter
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        text: entry.title
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: 15
                        font.weight: Font.Bold
                        height: 22.5
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                    }
                }

                Text {
                    Layout.fillWidth: true
                    text: entry.description
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 12
                    lineHeight: 1.25
                    wrapMode: Text.WordWrap
                    maximumLineCount: 3
                    elide: Text.ElideRight
                }

                Item { Layout.fillHeight: true }

                // 流程链与行动一起贴
                Flow {
                    Layout.fillWidth: true
                    spacing: 5
                    Repeater {
                        model: entry.flow
                        delegate: Row {
                            id: flowItem
                            required property int index
                            required property string modelData
                            spacing: 5
                            Rectangle {
                                // span`（border-box）
                                height: flowLabel.implicitHeight + 4
                                width: flowLabel.implicitWidth + 16
                                radius: 10
                                color: "transparent"
                                border.width: 1
                                border.color: Shell.theme.border
                                Text {
                                    id: flowLabel
                                    anchors.centerIn: parent
                                    text: flowItem.modelData
                                    color: Shell.theme.textDisabled
                                    font.pixelSize: 10
                                    height: 15
                                    verticalAlignment: Text.AlignVCenter
                                }
                            }
                            Text {
                                visible: flowItem.index < entry.flow.length - 1
                                anchors.verticalCenter: parent.verticalCenter
                                text: "›"
                                color: Shell.theme.borderStrong
                                font.pixelSize: 9
                            }
                        }
                    }
                }

                // {margin-top:2px;gap:6px;font-size:11.5px
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 4
                    Text {
                        text: entry.cta
                        textFormat: Text.PlainText
                        color: Shell.theme.accent
                        font.pixelSize: 12
                        font.weight: Font.DemiBold
                        height: 18
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                    }
                    Text {
                        text: "›"
                        color: Shell.theme.accent
                        font.pixelSize: 13
                    }
                }
            }

            MouseArea {
                id: entryMouse
                anchors.fill: parent
                enabled: entry.cardEnabled
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: { entry.forceActiveFocus(); entry.activated() }
            }
        }
    }

    // 状态 pill：圆点 + 文字，四色语义
    component StatePill: Rectangle {
        id: pill
        property string tone: "idle"      // done | active | idle | issue
        property string label: ""
        readonly property color toneColor: tone === "done" ? Shell.theme.success
                                          : tone === "active" ? Shell.theme.accent
                                          : tone === "issue" ? Shell.theme.failure
                                                             : Shell.theme.textSecondary
        implicitHeight: 20
        implicitWidth: pillRow.implicitWidth + 16
        radius: 10
        color: tone === "done" ? Qt.tint(Shell.theme.surface,
                                         Qt.rgba(Shell.theme.success.r, Shell.theme.success.g,
                                                 Shell.theme.success.b, 0.08))
             : tone === "active" ? Shell.theme.tint
             : tone === "issue" ? Shell.theme.failureTint
             : Shell.theme.surfaceAlt
        border.width: 1
        border.color: tone === "done" ? Qt.tint(Shell.theme.surface,
                                                Qt.rgba(Shell.theme.success.r, Shell.theme.success.g,
                                                        Shell.theme.success.b, 0.22))
                    : tone === "active" ? Qt.tint(Shell.theme.surface,
                                                  Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                                                          Shell.theme.accent.b, 0.30))
                    : tone === "issue" ? Shell.theme.failureBorder
                    : Shell.theme.border

        RowLayout {
            id: pillRow
            anchors.centerIn: parent
            spacing: 5
            Rectangle {
                Layout.preferredWidth: 5
                Layout.preferredHeight: 5
                radius: 2.5
                color: pill.toneColor
            }
            Text {
                text: pill.label
                textFormat: Text.PlainText
                color: pill.toneColor
                font.pixelSize: 10
                font.weight: Font.DemiBold
            }
        }
    }

    // 分区行
    component HomeSection: RowLayout {
        id: sec
        property string title: ""
        property string count: ""
        property string hint: ""
        property bool hintInteractive: false
        // 右侧附加 11px 文字链（如「全部项目 ›」）；为空时不占位
        property string linkText: ""
        signal hintActivated(Item entry)
        signal linkActivated()

        Layout.fillWidth: true
        Layout.topMargin: 20
        Layout.bottomMargin: 10
        spacing: 9

        Text {
            text: sec.title
            textFormat: Text.PlainText
            color: Shell.theme.text
            font.pixelSize: 14
            font.weight: Font.Bold
            height: 21
            verticalAlignment: Text.AlignVCenter
        }
        Text {
            visible: sec.count !== ""
            text: sec.count
            textFormat: Text.PlainText
            color: Shell.theme.textDisabled
            font.pixelSize: 10
            font.family: "Consolas"
            height: 15
            verticalAlignment: Text.AlignVCenter
        }
        Item { Layout.fillWidth: true }
        Text {
            visible: sec.hint !== ""
            text: sec.hint
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.pixelSize: 10
            height: 15
            verticalAlignment: Text.AlignVCenter
            HoverHandler { id: hintHover }
            MouseArea {
                id: hintArea
                objectName: sec.hintInteractive ? "homeInstallSettings" : ""
                anchors.fill: parent
                enabled: sec.hintInteractive
                hoverEnabled: true
                cursorShape: sec.hintInteractive ? Qt.PointingHandCursor : Qt.ArrowCursor
                onClicked: sec.hintActivated(hintArea)
            }
        }
        Text {
            visible: sec.linkText !== ""
            text: sec.linkText
            textFormat: Text.PlainText
            color: Shell.theme.accent
            font.pixelSize: 11
            font.weight: Font.DemiBold
            height: 15
            verticalAlignment: Text.AlignVCenter
            HoverHandler { id: linkHover }
            MouseArea {
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: sec.linkActivated()
            }
        }
    }

    // 最近项目卡
    component RecentCard: Rectangle {
        id: card
        required property int index
        required property string path
        required property string name
        required property string secondaryText
        required property bool secondaryIsError
        required property bool available
        required property string projectId
        required property string errorCode
        required property url coverUrl
        required property string completionText
        required property string completionDetail
        required property string completionState
        required property real completionRatio
        required property string category
        required property string workflow

        // 状态语义：绿=完成 / 橙=进行中 / 灰=未开始 / 红=问题（不可用或成品未知）
        readonly property string stateTone: !available || completionState === "unknown" ? "issue"
                                            : completionState === "checking" ? "active"
                                            : completionRatio >= 1 ? "done"
                                            : completionRatio > 0 ? "active"
                                                                   : "idle"
        readonly property string stateText: I18n.language === "" ? ""
                                            : stateTone === "done" ? I18n.text("flow.state.done")
                                            : stateTone === "active" ? I18n.text("flow.state.active")
                                            : stateTone === "issue" ? I18n.text("pack.stat.issues")
                                                                    : I18n.text("project.workspace.canvas.status.idle")

        // 列宽交给 GridLayout：卡片与末尾的补位项都是 fillWidth
        Layout.fillWidth: true
        Layout.preferredHeight: 219
        visible: index < 3
        radius: Shell.theme.radiusLg
        color: Shell.theme.surface
        border.width: activeFocus ? 2 : 1
        border.color: activeFocus ? Shell.theme.accent
                      : cardHover.hovered ? Shell.theme.borderStrong : Shell.theme.border
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: card.name
        Keys.onPressed: function(event) {
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                    || event.key === Qt.Key_Space) {
                Shell.client.openRecentAt(card.index)
                event.accepted = true
            } else if (event.key === Qt.Key_Menu) {
                recentMenu.popup()
                event.accepted = true
            }
        }

        HoverHandler { id: cardHover }
        // hover`
        transform: Translate {
            y: cardHover.hovered && Shell.theme.animationsEnabled ? -1 : 0
            Behavior on y {
                NumberAnimation { duration: Shell.theme.animationsEnabled ? 150 : 0; easing.type: Easing.OutCubic }
            }
        }

        Item {
            id: cover
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: 1
            height: 104
            clip: true
            Image {
                anchors.fill: parent
                source: customCover.status === Image.Ready ? "" : page.defaultCoverUrl
                fillMode: Image.PreserveAspectCrop
                asynchronous: true
                sourceSize: Qt.size(640, 320)
            }
            Image {
                id: customCover
                anchors.fill: parent
                source: card.coverUrl
                visible: status === Image.Ready
                fillMode: Image.PreserveAspectCrop
                asynchronous: true
                sourceSize: Qt.size(640, 320)
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 38
                gradient: Gradient {
                    GradientStop { position: 0; color: Qt.alpha(card.color, 0) }
                    GradientStop { position: 0.68; color: Qt.alpha(card.color, 0.88) }
                    GradientStop { position: 1; color: card.color }
                }
            }
        }
        Text {
            anchors.left: cover.left
            anchors.leftMargin: 12
            anchors.bottom: cover.bottom
            anchors.bottomMargin: 4
            text: card.workflow === "tools" ? "TOOLS" : card.category.toUpperCase()
            color: Shell.theme.textSecondary
            font.pixelSize: 9
            font.family: "Consolas"
            font.weight: Font.Bold
            font.letterSpacing: 1.4
            height: 13.5
            verticalAlignment: Text.AlignVCenter
        }
        StatePill {
            anchors.right: cover.right
            anchors.rightMargin: 10
            anchors.top: cover.top
            anchors.topMargin: 9
            tone: card.stateTone
            label: card.stateText
        }

        // `.pb{padding:14px 15px 15px;gap:9px}`
        ColumnLayout {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: cover.bottom
            anchors.bottom: parent.bottom
            anchors.leftMargin: 15
            anchors.rightMargin: 15
            anchors.topMargin: 14
            anchors.bottomMargin: 15
            spacing: 9

            Text {
                Layout.fillWidth: true
                text: card.name
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: 15
                font.weight: Font.Bold
                height: 22.5
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideRight
            }
            Text {
                Layout.fillWidth: true
                text: card.secondaryText
                textFormat: Text.PlainText
                color: card.secondaryIsError ? Shell.theme.warning : Shell.theme.textDisabled
                font.pixelSize: 10
                font.family: "Consolas"
                height: 16
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideRight
            }
            // `.bar2{height:4px;border-radius:2px}`
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 4
                Rectangle {
                    anchors.fill: parent
                    radius: 2
                    color: Shell.theme.surfaceAlt
                }
                Rectangle {
                    visible: card.completionRatio >= 0
                    width: Math.max(0, Math.min(1, card.completionRatio)) * parent.width
                    height: parent.height
                    radius: 2
                    color: Shell.theme.accent
                    Behavior on width {
                        enabled: Shell.theme.animationsEnabled
                        NumberAnimation {
                            duration: Shell.theme.durationSlow
                            easing { type: Easing.BezierSpline; bezierCurve: Shell.theme.curveEnter }
                        }
                    }
                }
            }
            Item { Layout.fillHeight: true }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Text {
                    Layout.fillWidth: true
                    text: card.completionText
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 10
                    font.family: "Consolas"
                    height: 15
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                    Accessible.description: card.completionDetail
                    ToolTip.visible: ratioHover.hovered
                    ToolTip.text: card.completionDetail
                    HoverHandler { id: ratioHover }
                }
                Text {
                    visible: card.completionRatio >= 0
                    text: Math.round(card.completionRatio * 100) + "%"
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 10
                    font.family: "Consolas"
                    height: 15
                    verticalAlignment: Text.AlignVCenter
                }
            }
        }

        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            cursorShape: Qt.PointingHandCursor
            onClicked: function(mouse) {
                card.forceActiveFocus()
                if (mouse.button === Qt.RightButton) recentMenu.popup()
                else Shell.client.openRecentAt(card.index)
            }
        }

        Menu {
            id: recentMenu
            MenuItem {
                visible: card.available
                height: visible ? implicitHeight : 0
                text: I18n.language !== "" ? I18n.text("home.cover_change") : ""
                onTriggered: { page.coverTarget = card.path; coverEditDialog.open() }
            }
            MenuItem {
                visible: card.available && card.coverUrl.toString() !== ""
                height: visible ? implicitHeight : 0
                text: I18n.language !== "" ? I18n.text("home.cover_reset") : ""
                onTriggered: Shell.client.resetProjectCover(card.path)
            }
            MenuItem {
                text: I18n.language !== "" ? I18n.text(card.errorCode === "project_needs_restore"
                      ? "home.manage_restore" : card.available ? "home.manage_delete" : "home.manage_remove") : ""
                onTriggered: {
                    if (card.errorCode === "project_needs_restore") {
                        Shell.client.restoreProject(card.path, card.projectId)
                    } else if (card.available) {
                        page.pendingPath = card.path
                        page.pendingId = card.projectId
                        page.pendingName = card.name
                        confirmScrollTimer.restart()
                    } else {
                        Shell.client.forgetRecent(card.path)
                    }
                }
            }
        }
    }

    ContinuousSpaceBackdrop {
        anchors.fill: parent
        retreat: page.entranceProgress
        surfaceWash: true
        // 稿子里首页是干净暖白底：波浪只留极轻底纹，不抢卡片
        opacity: 0.15
    }
    ScrollView {
        id: homeScroll
        anchors.fill: parent
        // `：1440 宽下左右各 28，窄窗按比例收但不小于 20
        readonly property int pageMargin: Math.max(20, Math.min(28, Math.round(page.width * 0.01945)))
        leftPadding: pageMargin
        rightPadding: pageMargin
        topPadding: 20
        // 页脚状态条离窗口状态栏 14（28-home ）
        bottomPadding: 14
        clip: true
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
        background: Item {}

        ColumnLayout {
            id: pageBody
            width: homeScroll.availableWidth
            height: Math.max(homeScroll.availableHeight, implicitHeight)
            spacing: 0

            // hd
            RowLayout {
                Layout.fillWidth: true
                Layout.bottomMargin: 14
                spacing: 14

                ColumnLayout {
                    Layout.fillWidth: true
                    // Qt 文本行盒比 CSS 行盒矮约 3px：补在列底，保持 hd 高度一致
                    Layout.bottomMargin: 3
                    spacing: 0
                    Text {
                        Layout.fillWidth: true
                        text: I18n.language !== "" ? I18n.text("home.kicker") : ""
                        font.capitalization: Font.AllUppercase
                        color: Shell.theme.accent
                        font.pixelSize: 10
                        font.letterSpacing: 1.6
                        font.weight: Font.Bold
                        height: 15
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        Layout.topMargin: 4
                        objectName: "homeGreetingTitle"
                        text: I18n.language !== "" ? I18n.text("home.greeting", {value0:
                              Shell.settings.loaded && Shell.settings.savedName.trim() !== ""
                              ? Shell.settings.savedName : I18n.text("home.creator")}) : ""
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: 22
                        font.weight: Font.Bold
                        font.letterSpacing: -0.22
                        height: 33
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        Layout.topMargin: 4
                        text: I18n.language !== "" ? I18n.text("home.today") : ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: 12
                        height: 18
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                    }
                }

                RowLayout {
                    Layout.alignment: Qt.AlignBottom
                    spacing: 8

                    ToolButton {
                        id: profileAvatar
                        objectName: "homeProfileEdit"
                        Layout.preferredWidth: 30
                        Layout.preferredHeight: 30
                        padding: 0
                        Accessible.name: I18n.language !== "" ? I18n.text("home.profile.edit") : ""
                        background: Item {}
                        contentItem: Item {
                            Rectangle {
                                anchors.fill: parent
                                radius: width / 2
                                color: Shell.theme.surfaceAlt
                                border.width: 1
                                border.color: Shell.theme.border
                            }
                            Image {
                                id: profileImage
                                objectName: "homeProfileImage"
                                anchors.fill: parent
                                anchors.margins: 1
                                source: Shell.settings.savedAvatarUrl
                                fillMode: Image.PreserveAspectCrop
                                asynchronous: true
                                sourceSize: Qt.size(60, 60)
                            }
                            Rectangle {
                                visible: profileImage.status !== Image.Ready
                                anchors.horizontalCenter: parent.horizontalCenter
                                anchors.top: parent.top
                                anchors.topMargin: 7
                                width: 10
                                height: 10
                                radius: 5
                                color: Shell.theme.textSecondary
                            }
                            Rectangle {
                                visible: profileImage.status !== Image.Ready
                                anchors.horizontalCenter: parent.horizontalCenter
                                anchors.bottom: parent.bottom
                                anchors.bottomMargin: 5
                                width: 17
                                height: 10
                                radius: 5
                                color: Shell.theme.textSecondary
                            }
                        }
                        onClicked: page.openSettings(profileAvatar, 0)
                    }

                    // 主题 controlHeight=34 / controlHeightSm=28 都不等于 30，显式 30
                    FxButton {
                        id: settingsButton
                        objectName: "homeSettingsButton"
                        tier: "header"
                        label: I18n.language !== "" ? I18n.text("home.card.settings_title") : ""
                        onActivated: page.openSettings(settingsButton, 0)
                    }
                    FxButton {
                        objectName: "homeOpenButton"
                        tier: "header"
                        label: I18n.homeOpen
                        enabled: Shell.client.canOpen
                        onActivated: folderDialog.open()
                    }
                    // :84 `<button class="btn p md">新建项目</button>.btn.primary
                    PrimaryButton {
                        objectName: "homeCreateButton"
                        tier: "header"
                        label: I18n.language !== "" ? I18n.text("home.create") : ""
                        enabled: Shell.client.state === "ready"
                        onActivated: page.createOpen = !page.createOpen
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 1
                color: Shell.theme.border
            }

            FailureBar {
                visible: Shell.client.hasError && Shell.client.lastErrorCode !== "project_needs_restore"
                text: Shell.client.lastError
                actionLabel: I18n.homeClose
                Layout.topMargin: 10
                onActionTriggered: Shell.client.clearError()
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: 10
                visible: Shell.settings.updates.available
                Text {
                    objectName: "homeUpdateStatus"
                    Layout.fillWidth: true
                    color: Shell.theme.accent
                    font.pixelSize: 13
                    font.weight: Font.DemiBold
                    text: Shell.settings.updates.status
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                }
                FxButton {
                    objectName: "homeUpdateNotes"
                    tier: "header"
                    label: qsTr("查看版本说明")
                    onActivated: Shell.settings.updates.openNotes()
                }
            }

            // 内容区：继续 / 开始（顺序随最近项目切换）
            ColumnLayout {
                id: sectionsHost
                Layout.fillWidth: true
                spacing: 0

                ColumnLayout {
                    id: recentSectionBlock
                    Layout.fillWidth: true
                    spacing: 0

                    // 继续
                    HomeSection {
                        title: I18n.language !== "" ? I18n.text("home.section.continue") : ""
                        // N = min(总数, 3)：只展示最近 3 个，计数与真实渲染一致
                        count: I18n.language !== "" ? I18n.text("home.section.continue_count",
                                                                {value0: Math.min(3, Shell.client.recentModel.count)}) : ""
                        hint: I18n.language !== "" ? I18n.text("home.section.sorted_recent") : ""
                        // 超过 3 个时右侧补「全部项目 ›」，入口不丢（Shell.showRecentProjects）
                        linkText: I18n.language !== "" && Shell.client.recentModel.count > 3
                                  ? I18n.text("home.recent.all") + " ›" : ""
                        onLinkActivated: Shell.showRecentProjects()
                    }

                    GridLayout {
                        id: recentGrid
                        objectName: "recentList"
                        Layout.fillWidth: true
                        // 最小高度，空态视觉换成下面的紧凑提示条，不再占大块空白
                        Layout.minimumHeight: 96
                        columns: 3
                        columnSpacing: 14
                        rowSpacing: 14

                        Repeater {
                            model: Shell.client.recentModel
                            // 只渲染最近修改/打开的 3 个：第 4 个起不显示
                            delegate: RecentCard {}
                        }
                        // 页面整体仍由 ScrollView 承载，最小窗只滚动
                        Rectangle {
                            id: recentEmptyBar
                            objectName: "recentEmptyBar"
                            visible: Shell.client.recentModel.count === 0
                            Layout.fillWidth: true
                            Layout.columnSpan: 3
                            Layout.preferredHeight: 48
                            Layout.maximumHeight: 48
                            Layout.alignment: Qt.AlignTop
                            radius: Shell.theme.radiusMd + 2
                            color: Shell.theme.surface
                            border.width: 1
                            border.color: Shell.theme.border

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 14
                                anchors.rightMargin: 14
                                spacing: 10
                                Text {
                                    Layout.fillWidth: true
                                    text: I18n.language !== "" ? I18n.text("home.empty") : ""
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: 12
                                    elide: Text.ElideRight
                                }
                                Text {
                                    text: I18n.language !== "" ? I18n.text("home.open") + " ›" : ""
                                    textFormat: Text.PlainText
                                    color: Shell.theme.accent
                                    font.pixelSize: 11
                                    font.weight: Font.DemiBold
                                    HoverHandler { id: emptyOpenHover }
                                    MouseArea {
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: folderDialog.open()
                                    }
                                }
                            }
                        }
                        // 补位：把最后一行的列数补满 3，等分宽度（无可见内容）
                        Repeater {
                            model: (3 - Math.min(3, Shell.client.recentModel.count) % 3) % 3
                            delegate: Item {
                                Layout.fillWidth: true
                                Layout.preferredHeight: 0
                            }
                        }
                    }
                }

                ColumnLayout {
                    id: startsSectionBlock
                    Layout.fillWidth: true
                    spacing: 0

                    // 开始
                    HomeSection {
                        title: I18n.language !== "" ? I18n.text("home.section.start") : ""
                        count: I18n.language !== "" ? I18n.text("home.section.start_count", {value0: 3}) : ""
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 14

                        HomeEntry {
                            id: projectEntry
                            objectName: "homeCardProject"
                            Layout.fillWidth: true
                            // `.start{...min-height:206px}`
                            Layout.preferredHeight: 206
                            arrivalOffset: 0.05
                            tag: "GSV"
                            cta: I18n.language !== "" ? I18n.text("home.flow.cta.workflow") : ""
                            title: I18n.language !== "" ? I18n.text("home.card.project_title") : ""
                            description: I18n.language !== "" ? I18n.text("home.card.project_desc") : ""
                            flow: I18n.language !== "" ? [I18n.text("home.flow.dataset"), I18n.text("home.flow.annotate"),
                                                          I18n.text("home.flow.format"), I18n.text("home.flow.train"),
                                                          I18n.text("home.flow.combine"), I18n.text("home.flow.produce")] : []
                            onActivated: {
                                const p = projectEntry.mapToItem(page, projectEntry.faceBounds.x, projectEntry.faceBounds.y)
                                page.workspaceEntryActivated(Qt.rect(p.x, p.y, projectEntry.faceBounds.width, projectEntry.faceBounds.height))
                                Shell.showProjectWorkspace("gsv")
                            }
                        }

                        HomeEntry {
                            id: toolsEntry
                            objectName: "homeCardTools"
                            Layout.fillWidth: true
                            Layout.preferredHeight: 206
                            arrivalOffset: 0.12
                            tag: "AUDIO"
                            cta: I18n.language !== "" ? I18n.text("home.flow.cta.tools") : ""
                            title: I18n.language !== "" ? I18n.text("home.card.tools_title") : ""
                            description: I18n.language !== "" ? I18n.text("home.card.tools_desc") : ""
                            flow: I18n.language !== "" ? [I18n.text("home.flow.import"), I18n.text("home.flow.tracks"),
                                                          I18n.text("home.flow.export")] : []
                            onActivated: {
                                page.workspaceEntryActivated(page.toolsEntryBounds())
                                Shell.showProjectWorkspace("tools")
                            }
                        }

                        HomeEntry {
                            id: voiceEntry
                            objectName: "homeCardVoice"
                            Layout.fillWidth: true
                            Layout.preferredHeight: 206
                            arrivalOffset: 0.19
                            tag: "TOOL"
                            cta: I18n.language !== "" ? I18n.text("home.flow.cta.voice") : ""
                            title: I18n.language !== "" ? I18n.text("home.card.voice_title") : ""
                            description: I18n.language !== "" ? I18n.text("home.card.voice_desc") : ""
                            flow: I18n.language !== "" ? [I18n.text("home.flow.split"), I18n.text("home.flow.align"),
                                                          I18n.text("home.flow.export")] : []
                            onActivated: Shell.openTool("clip")
                        }
                    }
                }
            }


            // 与设置「组件」页共用 components.overview 只读投影（不新增 IPC）
            HomeSection {
                title: I18n.language !== "" ? I18n.text("home.section.components") : ""
                count: I18n.language !== "" ? I18n.text("home.section.components_count") : ""
                hint: I18n.language !== "" ? I18n.text("home.section.install_hint") : ""
                hintInteractive: true
                onHintActivated: entry => page.openSettings(entry, 3)
            }

            GridLayout {
                Layout.fillWidth: true
                columns: 3
                columnSpacing: 14
                rowSpacing: 14

                Repeater {
                    model: Shell.components.items
                    delegate: Rectangle {
                        id: compTile
                        required property int index
                        visible: index < 3
                        required property string nameLabel
                        required property string stateLabel
                        required property string detailLabel
                        required property string sizeLabel
                        required property bool ready

                        // `.comp{padding:11px 13px;gap:11px;border-radius:10px}`
                        Layout.fillWidth: true
                        Layout.preferredHeight: 59
                        radius: 10
                        color: Shell.theme.surface
                        border.width: 1
                        border.color: Shell.theme.border

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 13
                            anchors.rightMargin: 13
                            spacing: 11

                            Rectangle {
                                Layout.preferredWidth: 30
                                Layout.preferredHeight: 30
                                radius: 8
                                color: compTile.ready
                                       ? Qt.tint(Shell.theme.surfaceAlt,
                                                 Qt.rgba(Shell.theme.success.r, Shell.theme.success.g,
                                                         Shell.theme.success.b, 0.12))
                                       : Shell.theme.surfaceAlt
                                border.width: 1
                                border.color: compTile.ready
                                              ? Qt.tint(Shell.theme.surface,
                                                        Qt.rgba(Shell.theme.success.r, Shell.theme.success.g,
                                                                Shell.theme.success.b, 0.26))
                                              : Shell.theme.borderStrong
                                Text {
                                    anchors.centerIn: parent
                                    text: compTile.nameLabel.substring(0, 2).toUpperCase()
                                    color: compTile.ready ? Shell.theme.success : Shell.theme.textSecondary
                                    font.pixelSize: 9
                                    font.family: "Consolas"
                                    font.weight: Font.Bold
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text {
                                    Layout.fillWidth: true
                                    text: compTile.nameLabel
                                    fontSizeMode: Text.HorizontalFit
                                    minimumPixelSize: 10
                                    textFormat: Text.PlainText
                                    color: Shell.theme.text
                                    font.pixelSize: 12
                                    font.weight: Font.Bold
                                    height: 18
                                    verticalAlignment: Text.AlignVCenter
                                    elide: Text.ElideRight
                                }
                                // 说明取只读投影的 detail/size，单行省略（不新造文案）
                                Text {
                                    Layout.fillWidth: true
                                    // comp .cw span：第二行说明。投影没有用途文案时退回尺寸
                                    readonly property string subtitle: compTile.detailLabel !== ""
                                        ? compTile.detailLabel
                                        : (compTile.sizeLabel !== ""
                                           && (I18n.language === ""
                                               || compTile.sizeLabel !== I18n.text("settings.components.unknown"))
                                           ? compTile.sizeLabel : compTile.stateLabel)
                                    text: subtitle
                                    visible: subtitle !== ""
                                    HoverHandler { id: componentHover }
                                    ToolTip.visible: truncated && componentHover.hovered
                                    ToolTip.delay: 400
                                    ToolTip.text: subtitle
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textDisabled
                                    font.pixelSize: 10
                                    height: 15
                                    verticalAlignment: Text.AlignVCenter
                                    maximumLineCount: 1
                                    elide: Text.ElideRight
                                }
                            }
                            StatePill {
                                tone: compTile.ready ? "done" : "idle"
                                label: compTile.stateLabel
                            }
                        }
                    }
                }
            }
            Text {
                Layout.fillWidth: true
                Layout.topMargin: 2
                visible: Shell.components.items.count === 0
                text: Shell.components.busy
                      ? (I18n.language !== "" ? I18n.text("settings.components.reading") : "")
                      : (I18n.language !== "" ? I18n.text("settings.components.no_snapshot") : "")
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                wrapMode: Text.WordWrap
            }

            // 内容不足一屏时把状态条压到窗口底部（28-home ）
            Item { Layout.fillHeight: true }

            // 页脚状态条
            Rectangle {
                id: statusStrip
                Layout.fillWidth: true
                Layout.preferredHeight: 46
                Layout.topMargin: 18
                radius: 10
                color: Shell.theme.surface
                border.width: 1
                border.color: Shell.theme.border

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 14
                    anchors.rightMargin: 14
                    spacing: 14

                    // `.pill{height:22px;padding:0 9px;radius:999;border:1px}`
                    Rectangle {
                        Layout.preferredHeight: 22
                        Layout.preferredWidth: stripPillRow.implicitWidth + 18
                        radius: 11
                        color: "transparent"
                        border.width: 1
                        border.color: Shell.theme.border
                        RowLayout {
                            id: stripPillRow
                            anchors.centerIn: parent
                            spacing: 6
                            Rectangle {
                                Layout.preferredWidth: 6
                                Layout.preferredHeight: 6
                                radius: 3
                                color: Shell.client.state === "ready" ? Shell.theme.success
                                                                     : Shell.theme.failure
                            }
                            Text {
                                text: Shell.client.stateLabel
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: 11
                            }
                        }
                    }
                    Text {
                        text: Shell.activeWorkSummary
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: 11
                        elide: Text.ElideRight
                    }
                    // 没有组件字段时整段（含竖线）隐藏
                    Rectangle {
                        visible: Shell.components.items.count > 0
                        Layout.preferredWidth: 1
                        Layout.preferredHeight: 14
                        color: Shell.theme.border
                    }
                    // 组件区状态：只取投影的第一项，不拼业务文案
                    Repeater {
                        model: Shell.components.items
                        delegate: RowLayout {
                            required property int index
                            required property string nameLabel
                            required property string stateLabel
                            visible: index === 0
                            spacing: 5
                            Text {
                                text: nameLabel + " " + stateLabel
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: 11
                            }
                        }
                    }
                    // 稿还有「磁盘充足」字段：本机没有对应数据源，整段（含它的分隔线）隐藏，不编造
                    Item { Layout.fillWidth: true }
                    // `最近打开 · <最近项目名>`：复用工作区「最近打开 」词条
                    Repeater {
                        model: Shell.client.recentModel
                        delegate: Text {
                            required property int index
                            required property string name
                            visible: index === 0
                            // 稿右侧是「最近打开 · <项目名>」：点号属于排版，不新增词条
                            text: I18n.language !== "" ? I18n.text("project.workspace.last_opened",
                                                                  {value0: "· " + name}) : ""
                            textFormat: Text.PlainText
                            color: Shell.theme.textDisabled
                            font.pixelSize: 11
                            font.family: "Consolas"
                        }
                    }
                }
            }
        // 删除确认：先点名、再确认；确认前不碰磁盘。
        Rectangle {
            visible: page.pendingPath !== ""
            Layout.fillWidth: true
            Layout.topMargin: 14
            implicitHeight: confirmRow.implicitHeight + 2 * Shell.theme.spaceSm
            radius: Shell.theme.radiusMd
            color: Shell.theme.surfaceAlt
            border.width: 1
            border.color: Shell.theme.failure
            RowLayout {
                id: confirmRow
                anchors.fill: parent
                anchors.margins: Shell.theme.spaceSm
                spacing: Shell.theme.spaceSm
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Text {
                        text: page.pendingName
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        font.weight: Font.DemiBold
                        elide: Text.ElideMiddle
                        Layout.fillWidth: true
                    }
                    Text {
                        text: I18n.language !== "" ? I18n.text("home.delete_hint") : ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }
                }
                FxButton {
                    label: I18n.language !== "" ? I18n.text("home.cancel") : ""
                    onActivated: {
                        page.pendingPath = ""
                        page.pendingId = ""
                        page.pendingName = ""
                    }
                }
                FxButton {
                    objectName: "homeDeleteConfirmButton"
                    label: I18n.language !== "" ? I18n.text("home.confirm_delete") : ""
                    onActivated: {
                        Shell.client.removeProject(page.pendingPath, page.pendingId)
                        page.pendingPath = ""
                        page.pendingId = ""
                        page.pendingName = ""
                    }
                }
            }
        }

        // ---- 新建项目（M5-A）：gsv / tools 共用一条 project.create ----
        PanelCard {
            id: createPanel
            Layout.fillWidth: true
            Layout.topMargin: 14
            visible: page.createOpen
            // 实心面：这一张会被滚动到（面板在主区下方），玻璃采样框不随滚动重算
            // 就会在卡底画出一条黑带（PanelCard.solidFace 的注释）。
            solidFace: true
            onVisibleChanged: if (visible) createScrollTimer.restart()
            title: I18n.language !== "" ? I18n.text("home.create") : ""
            subtitle: I18n.language !== "" ? I18n.text("home.create_sub") : ""

            ColumnLayout {
                Layout.fillWidth: true
                spacing: Shell.theme.spaceSm

                GridLayout {
                    Layout.fillWidth: true
                    columns: 4
                    columnSpacing: Shell.theme.spaceSm
                    rowSpacing: Shell.theme.spaceSm

                    Text {
                        text: I18n.language !== "" ? I18n.text("home.field_name") : ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.preferredWidth: 110
                    }
                    FxTextField {
                        id: nameField
                        objectName: "homeCreateName"
                        placeholderText: I18n.text("project.wizard.name.placeholder")
                        Layout.fillWidth: true
                        Layout.columnSpan: 3
                    }

                    Text {
                        text: I18n.language !== "" ? I18n.text("home.field_category") : ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.preferredWidth: 110
                    }
                    FxComboBox {
                        id: categoryCombo
                        objectName: "homeCreateCategory"
                        Layout.fillWidth: true
                        Layout.columnSpan: 3
                        model: page.categoryLabels
                        label: page.categoryLabels[currentIndex]
                        // 无外部绑定的独立用法：自接 activated 回写选中（组件内不写）。
                        onActivated: function (index) { currentIndex = index }
                    }

                    Text {
                        visible: categoryCombo.currentIndex === 1
                        text: I18n.language !== "" ? I18n.text("home.field_lyrics") : ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.preferredWidth: 110
                    }
                    FxComboBox {
                        id: lyricsCombo
                        visible: categoryCombo.currentIndex === 1
                        Layout.fillWidth: true
                        Layout.columnSpan: 3
                        model: page.lyricsLabels
                        label: page.lyricsLabels[currentIndex]
                        onActivated: function (index) { currentIndex = index }  // 独立用法自接（同上）
                    }

                    Text {
                        text: I18n.language !== "" ? I18n.text("home.field_parent") : ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.preferredWidth: 110
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.columnSpan: 3
                        spacing: Shell.theme.spaceSm
                        FxTextField {
                            id: parentField
                            objectName: "homeCreateParent"
                            Layout.fillWidth: true
                            placeholderText: I18n.language !== ""
                                             ? I18n.text("home.parent_default") : ""
                        }
                        FxButton {
                            objectName: "homeCreatePickParent"
                            label: I18n.language !== "" ? I18n.text("home.pick_parent") : ""
                            onActivated: parentDialog.open()
                        }
                    }

                    Text {
                        text: I18n.language !== "" ? I18n.text("home.field_language") : ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.preferredWidth: 110
                    }
                    FxComboBox {
                        id: languageCombo
                        objectName: "homeCreateLang"
                        Layout.fillWidth: true
                        Layout.columnSpan: 3
                        model: page.languageLabels
                        // 同 categoryCombo：label 也要防越界（标签表可能还没加载）。
                        label: currentIndex >= 0 && currentIndex < page.languageLabels.length
                               ? page.languageLabels[currentIndex] : ""
                        onActivated: function (index) { currentIndex = index }
                    }

                    Text {
                        visible: categoryCombo.currentIndex !== 2
                        text: I18n.language !== "" ? I18n.text("home.field_speakers") : ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.preferredWidth: 110
                    }
                    FxTextField {
                        id: speakersField
                        objectName: "homeCreateSpeakers"
                        placeholderText: I18n.text("home.speakers_required")
                        visible: categoryCombo.currentIndex !== 2
                        Layout.fillWidth: true
                        Layout.columnSpan: 3
                    }

                    Text {
                        text: I18n.language !== "" ? I18n.text("home.field_cover") : ""
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                        Layout.preferredWidth: 110
                        Layout.alignment: Qt.AlignVCenter
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.columnSpan: 3
                        spacing: Shell.theme.spaceSm

                        // 原图预览用 Fit（封面保留长宽比，剪成方形只是列表缩略图的
                        // 显示口径）——这里要让用户看见自己选的到底是整张还是半张。
                        // 框按 16:9 走：默认封面就是 16:9，不选时也看得到实际会得到什么。
                        Rectangle {
                            Layout.preferredWidth: 64
                            Layout.preferredHeight: 36
                            radius: Shell.theme.radiusSm
                            color: Shell.theme.surfaceAlt
                            border.width: 1
                            border.color: Shell.theme.borderStrong
                            Image {
                                id: createCoverArt
                                anchors.fill: parent
                                anchors.margins: 1
                                source: page.createCover.toString() !== ""
                                        ? page.createCover : page.defaultCoverUrl
                                fillMode: Image.PreserveAspectFit
                                // 用户挑的原图可能很大：异步 + 限定解码尺寸，
                                // 不在 GUI 线程整张解（AGENTS.md 解码不得阻塞界面）。
                                asynchronous: true
                                sourceSize: Qt.size(128, 72)
                            }
                            Text {
                                anchors.centerIn: parent
                                visible: createCoverArt.status !== Image.Ready
                                text: "V"
                                color: Shell.theme.textDisabled
                                font.pixelSize: Shell.theme.fontCaption
                                font.weight: Font.DemiBold
                            }
                        }

                        Text {
                            Layout.fillWidth: true
                            text: page.createCover.toString() !== ""
                                  ? Shell.localPath(page.createCover)
                                  : (I18n.language !== "" ? I18n.text("home.cover_none") : "")
                            color: page.createCover.toString() !== ""
                                   ? Shell.theme.textSecondary : Shell.theme.textDisabled
                            font.pixelSize: Shell.theme.fontCaption
                            elide: Text.ElideMiddle
                        }
                        FxButton {
                            objectName: "homeCreatePickCover"
                            label: I18n.language !== "" ? I18n.text("home.cover_pick") : ""
                            onActivated: coverDialog.open()
                        }
                        FxButton {
                            objectName: "homeCreateClearCover"
                            visible: page.createCover.toString() !== ""
                            label: I18n.language !== "" ? I18n.text("home.cover_clear") : ""
                            onActivated: page.createCover = ""
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Shell.theme.spaceSm
                    Item { Layout.fillWidth: true }
                    FxButton {
                        label: I18n.language !== "" ? I18n.text("home.cancel") : ""
                        onActivated: page.createOpen = false
                    }
                    FxButton {
                        objectName: "homeCreateConfirm"
                        label: I18n.language !== "" ? I18n.text("home.create_confirm") : ""
                        enabled: Shell.client.state === "ready" && !Shell.client.busy
                                 && nameField.text.trim().length > 0
                                 && (page.workflowKeys[categoryCombo.currentIndex] === "tools"
                                     || /[^,、，\s]/.test(speakersField.text))
                        onActivated: {
                            Shell.client.createProject(
                                nameField.text,
                                page.categoryKeys[categoryCombo.currentIndex],
                                page.workflowKeys[categoryCombo.currentIndex],
                                parentField.text,
                                page.languageKeys[languageCombo.currentIndex],
                                page.workflowKeys[categoryCombo.currentIndex] === "tools" ? "" : speakersField.text,
                                categoryCombo.currentIndex === 1
                                ? page.lyricsKeys[lyricsCombo.currentIndex] : "",
                                page.createCover)
                        }
                        Connections {
                            target: Shell.client
                            enabled: page.createOpen
                            function onProjectOpened() { page.createOpen = false }
                        }
                    }
                }
            }
        }
            }
    }
    Timer {
        id: confirmScrollTimer
        interval: 60
        onTriggered: homeScroll.contentItem.contentY = Math.max(0, pageBody.implicitHeight - homeScroll.availableHeight)
    }
}
