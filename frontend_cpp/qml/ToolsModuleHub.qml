import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

FocusScope {
    id: hub
    objectName: "toolsModuleHub"
    signal categoryRequested(string category)
    property alias projectHost: projectHost
    property alias projectFlick: detailScroll
    property var modelEditor
    readonly property bool patchActive: activeIndex === 2 && !!patchPage.item && patchPage.item.editing
    readonly property bool waveActive: activeIndex === 1 && waveProjectId.length > 0
    readonly property bool wavePage: activeIndex === 1 && !waveActive
    property bool waveSurfaceVisible: true
    property string waveProjectId: ""
    property string waveProjectName: ""
    property real wavePageY: 0
    function confirmWorkspaceLeave() { return !waveLoader.item || waveLoader.item.confirmLeave() }
    function syncVoiceRoute() {
        if (Shell.workspaceView === "tools_projects" && activeIndex !== 0) {
            if (activeIndex >= 0) {
                morph.stop()
                activeIndex = 0
                detailScroll.contentY = 0
                entering = true
                expansion = 1
                backButton.forceActiveFocus()
            } else openCard(0)
        } else if (Shell.workspaceView === "recent" && activeIndex === 0 && entering)
            goBack()
    }
    Component.onCompleted: syncVoiceRoute()
    Connections {
        target: Shell
        function onWorkspaceChanged() {
            if (Shell.workspaceWorkflow === "tools" && Shell.page === 7) hub.syncVoiceRoute()
        }
        function onPageChanged() {
            if (Shell.workspaceWorkflow === "tools" && Shell.page === 7) hub.syncVoiceRoute()
        }
    }

    readonly property real gutter: Math.max(32, (width - 1260) / 2)
    readonly property real columnWidth: Math.max(1, width - 2 * gutter)
    property int activeIndex: -1
    property real expansion: 0
    property bool entering: false
    readonly property Item activeCard: cards.itemAt(activeIndex)
    property rect sourceFace: Qt.rect(0, 0, 0, 0)
    property point sourceTitle: Qt.point(0, 0)
    readonly property real detailReveal: Math.max(0, Math.min(1, (expansion - 0.68) / 0.32))

    function label(key) { return I18n.language ? I18n.text(key) : "" }
    function measureCard() {
        // The source may be only partly visible after scrolling on a small display.
        const card = activeCard
        if (!card) return
        const top = card.mapToItem(hub, 0, 0)
        const y = Math.max(overview.y, top.y)
        sourceFace = Qt.rect(top.x, y, card.width, Math.max(0, Math.min(overview.height, top.y + card.height) - y))
        sourceTitle = card.titleItem.mapToItem(hub, 0, 0)
    }
    function settle() {
        if (entering) {
            backButton.forceActiveFocus(Qt.OtherFocusReason)
        } else {
            const card = activeCard
            activeIndex = -1
            if (card) card.forceActiveFocus(Qt.OtherFocusReason)
        }
    }
    function moveTo(open) {
        morph.stop()
        entering = open
        const end = open ? 1 : 0
        if (!Shell.theme.animationsEnabled || Math.abs(expansion - end) < 0.001) {
            expansion = end
            settle()
            return
        }
        morph.from = expansion
        morph.to = end
        morph.start()
    }
    function openCard(index) {
        if (activeIndex >= 0) return
        if (index === 3 && Shell.showPreviewNotice()) return
        overview.cancelFlick()
        waveProjectId = ""
        waveProjectName = ""
        activeIndex = index
        detailScroll.contentY = 0
        measureCard()
        hub.forceActiveFocus()
        moveTo(true)
        if (index === 0 && Shell.workspaceView !== "tools_projects") Shell.showRecentProjects()
    }
    function openWaveProject(projectId, name) {
        if (!wavePage || !entering || !projectId) return
        detailScroll.cancelFlick()
        wavePageY = detailScroll.contentY
        waveProjectName = name
        waveProjectId = projectId
        detailScroll.contentY = 0
        backButton.forceActiveFocus(Qt.OtherFocusReason)
    }
    function goBack() {
        if (activeIndex < 0) return false
        if (entering) {
            if (hub.patchActive) {
                patchPage.item.leaveProject()
                return true
            }
            if (waveActive) {
                if (!confirmWorkspaceLeave()) return true
                waveProjectId = ""
                waveProjectName = ""
                detailScroll.contentY = Math.min(wavePageY, Math.max(0, detailScroll.contentHeight - detailScroll.height))
                backButton.forceActiveFocus(Qt.OtherFocusReason)
                return true
            }
            const backFromVoice = activeIndex === 0 && Shell.workspaceView === "tools_projects"
            measureCard()
            hub.forceActiveFocus()
            moveTo(false)
            if (backFromVoice) Shell.showProjectWorkspace("tools")
        }
        return true
    }
    function revealFocus(card) {
        if (activeIndex >= 0) return
        const top = card.mapToItem(overview.contentItem, 0, 0).y
        if (top < overview.contentY) overview.contentY = Math.max(0, top - 8)
        else if (top + card.height > overview.contentY + overview.height)
            overview.contentY = Math.min(overview.contentHeight - overview.height,
                                        top + card.height + 8 - overview.height)
    }
    Keys.onEscapePressed: function(event) { event.accepted = goBack() }
    NumberAnimation {
        id: morph
        target: hub
        property: "expansion"
        duration: Math.max(1, Math.round(Math.abs(to - from)
                          * (hub.entering ? Shell.theme.durationSlow : Shell.theme.durationExitSlow)))
        easing.type: Easing.BezierSpline
        easing.bezierCurve: hub.entering ? Shell.theme.curveEnter : Shell.theme.curveExit
        onFinished: hub.settle()
    }

    Flickable {
        id: overview
        objectName: "moduleToolsOverview"
        anchors.fill: parent
        clip: true
        visible: hub.activeIndex < 0 || hub.expansion < 1
        enabled: hub.activeIndex < 0
        opacity: 1 - Math.min(1, hub.expansion * 1.8)
        contentWidth: width
        contentHeight: deck.y + deck.height + 32
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }

        Text {
            id: heading
            x: hub.gutter; y: 30
            width: hub.columnWidth
            text: hub.label("tools.title")
            // 设计层梯级：枢纽主标题 22，原 44/37 是展示级 hero 字号，与其它页不一致
            font.pixelSize: overview.width >= 1100 ? 22 : 20
            font.weight: Font.Bold
            color: Shell.theme.text
        }
        Text {
            id: subtitle
            x: hub.gutter; y: heading.y + heading.height + 5
            width: hub.columnWidth - countBlock.width - 20
            text: hub.label("module.tools.intro")
            wrapMode: Text.Wrap
            font.pixelSize: Shell.theme.fontBody
            color: Shell.theme.textSecondary
        }
        Row {
            id: countBlock
            x: hub.width - hub.gutter - width
            anchors.bottom: subtitle.bottom
            spacing: 9
            Rectangle { width: 1; height: 24; color: Shell.theme.borderStrong }
            Text {
                text: "04"
                id: countNumber
                font.pixelSize: 23; font.weight: Font.DemiBold
                color: Shell.theme.text
            }
            Text {
                anchors.baseline: countNumber.baseline
                text: hub.label("module.tools.count")
                font.pixelSize: Shell.theme.fontCaption; color: Shell.theme.textSecondary
            }
        }
        Rectangle {
            id: rule
            x: hub.gutter; y: subtitle.y + subtitle.height + 19
            width: hub.columnWidth; height: 1; color: Shell.theme.border
        }
        Rectangle {
            id: deck
            objectName: "moduleToolsCardDeck"
            x: hub.gutter; y: rule.y + 18
            width: hub.columnWidth
            height: deckHeader.height + grid.height + grid.inset * 2
            radius: Shell.theme.radiusMd
            color: Shell.theme.surfaceAlt
            border.width: 1; border.color: Shell.theme.border
            Item {
                id: deckHeader
                width: parent.width; height: 46
                Text {
                    anchors.left: parent.left; anchors.leftMargin: grid.inset
                    anchors.verticalCenter: parent.verticalCenter
                    text: hub.label("home.card.tools_pick")
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontBody; font.weight: Font.DemiBold
                }
                Rectangle {
                    anchors.bottom: parent.bottom; width: parent.width; height: 1
                    color: Shell.theme.border
                }
            }
            Item {
                id: grid
                readonly property int inset: 16
                readonly property int gap: 12
                readonly property bool dual: width >= 898
                readonly property real heroWidth: dual ? Math.round((width - gap) * 0.565) : width
                readonly property int heroHeight: dual ? Math.round(Math.max(356, Math.min(420, width * 0.34))) : 282
                readonly property real sideHeight: dual ? (heroHeight - 2 * gap) / 3 : 112
                x: inset; y: deckHeader.height + inset
                width: deck.width - 2 * inset
                height: dual ? heroHeight : heroHeight + 3 * (gap + sideHeight)
                Repeater {
                    id: cards
                    model: 4
                    delegate: ModuleToolCard {
                        id: tile
                        required property int index
                        cardIndex: index
                        objectName: "moduleToolsCard" + index
                        x: index > 0 && grid.dual ? grid.heroWidth + grid.gap : 0
                        y: index === 0 ? 0 : (grid.dual ? 0 : grid.heroHeight + grid.gap)
                                              + (index - 1) * (grid.sideHeight + grid.gap)
                        width: index === 0 ? grid.heroWidth : grid.width - x
                        height: index === 0 ? grid.heroHeight : grid.sideHeight
                        opacity: index === hub.activeIndex ? 0 : 1
                        onClicked: hub.openCard(index)
                        onActiveFocusChanged: if (activeFocus && (focusReason === Qt.TabFocusReason
                                                     || focusReason === Qt.BacktabFocusReason)) hub.revealFocus(tile)
                    }
                }
            }
        }
    }

    Flickable {
        id: detailScroll
        objectName: "moduleToolsDetail"
        anchors.fill: parent
        clip: true
        visible: hub.activeIndex >= 0
        enabled: hub.expansion === 1 && !morph.running
        opacity: hub.detailReveal
        interactive: !hub.waveActive && !hub.patchActive
        contentWidth: width
        contentHeight: hub.waveActive || hub.patchActive ? height
                     : (hub.wavePage ? waveTable.y + waveTable.height
                        : hub.activeIndex === 2 ? patchPage.y + patchPage.height
                        : projectHost.visible ? projectHost.y + projectHost.height : detail.y + detail.height) + 32
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }

        Item {
            id: projectHost
            visible: hub.activeIndex === 0
            x: detail.x; y: detail.y + detail.height + 16
            width: detail.width; height: childrenRect.height
        }
        Loader {
            id: waveTable
            active: hub.activeIndex === 1
            visible: hub.wavePage
            x: detail.x; y: detail.y + detail.height + 16
            width: detail.width
            sourceComponent: WaveProjects {
                onProjectRequested: function(projectId, name) { hub.openWaveProject(projectId, name) }
            }
        }

        Loader {
            id: patchPage
            active: hub.activeIndex === 2
            x: hub.gutter
            width: hub.columnWidth
            y: hub.patchActive ? 8 : detail.y + detail.height + 16
            height: hub.patchActive ? detailScroll.height - 16 : (item ? item.implicitHeight : 0)
            sourceComponent: PatchProjects {
                modelEditor: hub.modelEditor
                onEditingChanged: detailScroll.contentY = 0
            }
        }
        Rectangle {
            id: detail
            visible: !hub.patchActive
            x: hub.waveActive ? 8 : hub.gutter; y: hub.waveActive ? 6 : 26
            width: hub.waveActive ? parent.width - 16 : hub.columnWidth
            height: hub.waveActive ? detailScroll.height - 12 : detailBody.y + detailBody.height + 32
            radius: Shell.theme.radiusMd
            color: Shell.theme.surface
            border.color: Shell.theme.border; border.width: 1
            readonly property int inset: width >= 750 ? 32 : 20
            Text {
                visible: !hub.waveActive
                x: detail.inset; y: 24
                text: hub.label("tools.title")
                font.pixelSize: Shell.theme.fontCaption; color: Shell.theme.accentText
            }
            FxButton {
                id: backButton
                objectName: "moduleToolsReturn"
                anchors.right: parent.right; anchors.rightMargin: detail.inset
                y: 17; compact: true
                label: "←  " + (hub.waveActive ? qsTr("返回项目列表") : hub.label("module.tools.back"))
                onActivated: hub.goBack()
                Accessible.role: Accessible.Button
                Accessible.name: label
            }
            PrimaryButton {
                id: newWave
                objectName: hub.activeIndex === 2 ? "patchNew" : "waveNewProject"
                visible: hub.wavePage || hub.activeIndex === 2
                enabled: hub.activeIndex === 2 ? !!patchPage.item && !patchPage.item.busy : !!waveTable.item
                anchors.right: parent.right
                anchors.rightMargin: detail.inset
                anchors.verticalCenter: detailHeading.verticalCenter
                label: qsTr("＋ 新建")
                onActivated: (hub.activeIndex === 2 ? patchPage.item : waveTable.item).beginCreate()
            }
            Text {
                id: detailHeading
                objectName: "moduleToolsDetailTitle"
                x: detail.inset; y: hub.waveActive ? 15 : 76
                width: detail.width - 2 * detail.inset - (hub.wavePage || hub.activeIndex === 2 ? newWave.width + 16 : 0)
                text: hub.activeCard ? hub.activeCard.titleText : ""
                color: Shell.theme.text; font.pixelSize: hub.waveActive ? 23 : 38; font.weight: Font.Bold
                wrapMode: Text.Wrap
            }
            Text {
                visible: hub.waveActive && text.length > 0
                anchors.left: detailHeading.left
                anchors.leftMargin: detailHeading.implicitWidth + 18
                anchors.right: backButton.left
                anchors.rightMargin: 12
                anchors.verticalCenter: backButton.verticalCenter
                text: hub.waveProjectName
                textFormat: Text.PlainText
                elide: Text.ElideMiddle
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontBody
            }
            Loader {
                id: waveLoader
                objectName: "waveRemixComponentLoader"
                active: hub.waveActive && hub.entering && hub.expansion === 1 && !morph.running
                x: 1; y: 64; width: parent.width - 2; height: parent.height - y - 1
                sourceComponent: WaveWorkspaceHost {
                    id: nativeWave
                    projectId: hub.waveProjectId
                    visible: hub.waveSurfaceVisible
                    objectName: "waveRemixWorkspace"
                    onBackRequested: hub.goBack()
                    onProjectOpened: if (waveTable.item) waveTable.item.recordOpened(nativeWave.projectId)
                    Text {
                        anchors.centerIn: parent
                        width: Math.max(1, parent.width - 40)
                        text: nativeWave.statusText
                        visible: text.length > 0
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontBody
                        wrapMode: Text.Wrap
                        horizontalAlignment: Text.AlignHCenter
                    }
                }
            }
            Column {
                id: detailBody
                visible: !hub.waveActive
                x: detail.inset; y: detailHeading.y + detailHeading.height + 8
                width: detail.width - 2 * detail.inset
                spacing: 22
                Text {
                    width: parent.width
                    text: hub.activeIndex === 1 ? hub.label("module.tools.remix.detail")
                          : hub.activeCard ? hub.activeCard.descriptionText : ""
                    color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontBody
                    wrapMode: Text.Wrap
                }
                Column {
                    visible: hub.activeIndex === 0
                    width: parent.width; spacing: 14
                    Rectangle { height: 1; width: parent.width; color: Shell.theme.border }
                    Text {
                        text: hub.label("module.tools.voice.paths")
                        width: parent.width; wrapMode: Text.Wrap
                        font.pixelSize: Shell.theme.fontBody; color: Shell.theme.textSecondary
                    }
                    Row {
                        spacing: 12
                        Repeater {
                            model: ["air", "land"]
                            delegate: FxButton {
                                required property string modelData
                                objectName: "moduleToolsVoice_" + modelData
                                width: Math.min(230, (detailBody.width - 12) / 2)
                                height: 48
                                label: hub.label("category." + modelData)
                                enabled: Shell.client.state === "ready" && !Shell.client.busy
                                Accessible.role: Accessible.Button
                                Accessible.name: label
                                onActivated: hub.categoryRequested(modelData)
                            }
                        }
                    }
                }
            }
        }
    }

    // Only this surface and its title travel; both pages keep their own layout.
    Rectangle {
        id: sharedFace
        visible: morph.running
        clip: true
        enabled: false
        readonly property point destination: Qt.point(detail.x, detail.y - detailScroll.contentY)
        readonly property point destinationTitle: Qt.point(destination.x + detailHeading.x,
                                                          destination.y + detailHeading.y)
        function mix(a, b) { return a + (b - a) * hub.expansion }
        function blend(a, b) {
            return Qt.rgba(mix(a.r, b.r), mix(a.g, b.g), mix(a.b, b.b), 1)
        }
        x: mix(hub.sourceFace.x, destination.x)
        y: mix(hub.sourceFace.y, destination.y)
        width: mix(hub.sourceFace.width, detail.width)
        height: mix(hub.sourceFace.height, detail.height)
        radius: Shell.theme.radiusMd
        opacity: 1 - hub.detailReveal
        color: hub.activeCard ? blend(hub.activeCard.surfaceColor, Shell.theme.surface) : Shell.theme.surface
        border.color: Shell.theme.border
        Text {
            x: sharedFace.mix(hub.sourceTitle.x, sharedFace.destinationTitle.x) - sharedFace.x
            y: sharedFace.mix(hub.sourceTitle.y, sharedFace.destinationTitle.y) - sharedFace.y
            text: hub.activeCard ? hub.activeCard.titleText : ""
            font.pixelSize: hub.activeCard ? sharedFace.mix(hub.activeCard.titleItem.font.pixelSize,
                                                           detailHeading.font.pixelSize) : detailHeading.font.pixelSize
            font.weight: Font.Bold
            color: hub.activeCard ? sharedFace.blend(hub.activeCard.titleColor, detailHeading.color) : detailHeading.color
        }
    }
}
