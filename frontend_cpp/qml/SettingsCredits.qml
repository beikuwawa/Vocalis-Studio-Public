pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Effects
import Vocalis 1.0

Item {
    id: page
    objectName: "settingsCredits"
    readonly property var roster: Shell.settings.credits
    readonly property bool cardVisible: detail.visible
    readonly property bool detailVisible: cardVisible || documentView.visible
    readonly property bool compact: width <= 620
    function label(key) { return I18n.language !== "" ? I18n.text("about." + key) : "" }
    function closeDetail() {
        if (!documentView.visible) { detail.close(); return }
        documentView.visible = false
        documentView.origin.forceActiveFocus()
    }
    function readNotice(button, thirdParty) {
        documentView.origin = button
        documentView.visible = true
        body.text = Shell.settings.licenseText(thirdParty)
                || label(thirdParty ? "notices_missing" : "missing")
        body.cursorPosition = 0
        documentScroll.contentItem.contentY = 0
        documentBack.forceActiveFocus()
    }

    component Heading: Text {
        color: Shell.theme.text
        font.pixelSize: 19
        font.weight: Font.Bold
    }
    component Divider: Rectangle {
        width: article.width
        height: 1
        color: Shell.theme.border
    }
    component Roster: GridLayout {
        id: grid
        required property var people
        width: columns * tileWidth + (columns - 1) * columnSpacing
        columnSpacing: 14
        rowSpacing: 14
        columns: page.compact ? 1 : Math.min(people.length, Math.max(1, Math.floor((article.width + columnSpacing) / (220 + columnSpacing))))
        readonly property real tileWidth: Math.min(page.compact ? 236 : 245,
            Math.floor((article.width - (columns - 1) * columnSpacing) / columns))
        Repeater {
            model: grid.people
            delegate: AbstractButton {
                id: tile
                required property var modelData
                objectName: "creditTile_" + modelData.id
                Layout.preferredWidth: grid.tileWidth
                Layout.maximumWidth: grid.tileWidth
                Layout.fillHeight: true
                implicitHeight: picture.height + info.implicitHeight + 34
                padding: 0
                hoverEnabled: true
                activeFocusOnTab: true
                Accessible.name: modelData.name + " " + modelData.role
                HoverHandler { cursorShape: Qt.PointingHandCursor }
                Keys.onReturnPressed: tile.clicked()
                onClicked: {
                    scroll.cancelFlick()
                    detail.present(tile, face, modelData)
                }
                onVisualFocusChanged: {
                    if (!visualFocus || detail.visible) return
                    const top = mapToItem(scroll.contentItem, 0, 0).y
                    if (top < scroll.contentY) scroll.contentY = top
                    else if (top + height > scroll.contentY + scroll.height)
                        scroll.contentY = top + height - scroll.height
                }
                contentItem: Item {
                    Rectangle {
                        id: face
                        objectName: "creditFace_" + tile.modelData.id
                        width: parent.width
                        height: parent.height
                        radius: 16
                        color: "#ffffff"
                        property real lift: tile.hovered && !detail.visible ? 1 : 0
                        y: tile.down ? -1 : tile.hovered && !detail.visible ? -4 : 0
                        Behavior on y {
                            enabled: Shell.theme.animationsEnabled
                            NumberAnimation {
                                duration: 240
                                easing.type: Easing.BezierSpline
                                easing.bezierCurve: [0.22, 0.74, 0.2, 1, 1, 1]
                            }
                        }
                        Behavior on lift {
                            enabled: Shell.theme.animationsEnabled
                            NumberAnimation { duration: 240; easing.type: Easing.BezierSpline; easing.bezierCurve: [0.25, 0.1, 0.25, 1, 1, 1] }
                        }
                        CardShadow { anchors.fill: parent; cornerRadius: face.radius }
                        Rectangle {
                            z: -1
                            anchors.fill: parent
                            anchors.margins: -3
                            anchors.topMargin: 5
                            anchors.bottomMargin: -11
                            radius: 19
                            color: "#46321d"
                            opacity: 0.055 * face.lift
                            layer.enabled: face.lift > 0 && GraphicsInfo.api !== GraphicsInfo.Software
                            layer.effect: MultiEffect { blurEnabled: true; blurMax: 26; blur: 1 }
                        }
                        CreditPortrait {
                            id: picture
                            objectName: "creditArt_" + tile.modelData.id
                            x: 1; y: 1
                            width: parent.width - 2
                            height: Math.round(width / 1.38)
                            person: tile.modelData
                        }
                        Column {
                            id: info
                            x: 18
                            y: picture.y + picture.height + 15
                            width: parent.width - 36
                            spacing: 7
                            Text {
                                width: parent.width
                                text: tile.modelData.name
                                color: "#222120"
                                font.pixelSize: 23
                                font.weight: Font.Bold
                                font.letterSpacing: -0.8
                                wrapMode: Text.Wrap
                            }
                            Text {
                                width: parent.width
                                text: tile.modelData.role
                                color: "#645c55"
                                font.pixelSize: 14
                                lineHeight: 1.08
                                wrapMode: Text.Wrap
                            }
                        }
                        Rectangle {
                            anchors.fill: parent
                            color: "transparent"
                            radius: face.radius
                            border.width: tile.visualFocus ? 2 : 1
                            border.color: tile.visualFocus ? Shell.theme.accent : tile.hovered ? "#d7bda7" : "#e5dfd9"
                            Behavior on border.color { enabled: Shell.theme.animationsEnabled; ColorAnimation { duration: 240 } }
                        }
                    }
                }
            }
        }
    }

    Flickable {
        id: scroll
        visible: !documentView.visible
        objectName: "creditsScroll"
        anchors.fill: parent
        clip: true
        interactive: !detail.visible
        contentWidth: width
        contentHeight: article.height + article.y + 44
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        ScrollBar.vertical: VScrollBar {}
        Column {
            id: article
            width: Math.min(1056, Math.max(1, scroll.width - (page.compact ? 38 : 64)))
            x: Math.round((scroll.width - width) / 2)
            y: page.compact ? 16 : 28
            Column {
                width: parent.width
                spacing: 9
                Heading { text: page.label("title"); font.pixelSize: 25 }
                Text {
                    objectName: "aboutVersion"
                    width: parent.width
                    readonly property string product: Shell.windowTitle.split(" · ")[0]
                    text: (product === "Vocalis Studio" ? (Qt.application.version
                            ? qsTr("版本 %1").arg(Qt.application.version) : page.label("dev")) : product)
                          + (Shell.settings.updates.build ? qsTr(" · 构建 %1").arg(Shell.settings.updates.build) : "")
                    color: Shell.theme.accentPressed
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                }
                Text {
                    width: parent.width
                    text: page.label("intro")
                    wrapMode: Text.Wrap
                    color: Shell.theme.text
                    font.pixelSize: 15
                }
                Text {
                    width: parent.width
                    text: page.label("scope")
                    wrapMode: Text.Wrap
                    color: Shell.theme.textSecondary
                    font.pixelSize: 14
                }
                Flow {
                    width: parent.width
                    spacing: 8
                    FxButton {
                        id: licenseButton
                        objectName: "aboutLicense"
                        compact: true
                        label: page.label("license")
                        onActivated: page.readNotice(licenseButton, false)
                    }
                    FxButton {
                        id: noticesButton
                        objectName: "aboutNotices"
                        compact: true
                        label: page.label("notices")
                        onActivated: page.readNotice(noticesButton, true)
                    }
                    FxButton {
                        compact: true
                        label: page.label("site")
                        onActivated: Qt.openUrlExternally("https://github.com/beikuwawa/Vocalis-Studio")
                    }
                }
            }
            Item { width: 1; height: 22 }
            Divider {}
            Item { width: 1; height: 22 }
            Item {
                width: parent.width
                height: (page.compact ? hint.y + hint.height : intro.height) + (page.compact ? 18 : 26)
                Column {
                    id: intro
                    spacing: 8
                    Heading {
                        text: page.roster.title
                        font.pixelSize: Math.max(33, Math.min(54, page.width * 0.06))
                        font.letterSpacing: -2
                    }
                }
                Text {
                    id: hint
                    x: page.compact ? 0 : parent.width - width
                    y: page.compact ? intro.height + 10 : intro.height - height - 2
                    text: page.label("details")
                    font.pixelSize: 16
                    color: Shell.theme.textSecondary
                }
            }
            Divider {}
            Item { width: 1; height: page.compact ? 24 : 32 }
            Heading { text: page.roster.developerTitle }
            Item { width: 1; height: 16 }
            Roster { people: page.roster.developers }
            Item { width: 1; height: 36 }
            Divider {}
            Item { width: 1; height: 23 }
            Heading { text: page.roster.thanksTitle }
            Item { width: 1; height: 8 }
            Text {
                objectName: "creditsRankNote"
                text: page.roster.rankNote
                font.pixelSize: 14
                color: Shell.theme.textSecondary
            }
            Item { width: 1; height: 14 }
            Roster { people: page.roster.thanks }
        }
    }

    ColumnLayout {
        id: documentView
        property Item origin
        anchors.fill: parent
        anchors.margins: page.compact ? 16 : 28
        visible: false
        spacing: 14
        Shortcut {
            sequence: "Escape"
            enabled: documentView.visible
            onActivated: page.closeDetail()
        }
        RowLayout {
            Layout.fillWidth: true
            Heading {
                Layout.fillWidth: true
                text: documentView.origin ? documentView.origin.label : ""
                wrapMode: Text.Wrap
            }
            FxButton {
                id: documentBack
                objectName: "aboutReturn"
                compact: true
                label: page.label("return")
                onActivated: page.closeDetail()
            }
        }
        ScrollView {
            id: documentScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ScrollBar.vertical: VScrollBar {}
            TextArea {
                id: body
                objectName: "aboutDocumentText"
                readOnly: true
                selectByMouse: true
                textFormat: TextEdit.PlainText
                wrapMode: TextEdit.Wrap
                color: Shell.theme.text
                font.pixelSize: 15
                rightPadding: 18
                background: null
            }
        }
    }
    CreditDialog { id: detail }
}
