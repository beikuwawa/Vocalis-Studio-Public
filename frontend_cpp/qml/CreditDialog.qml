pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Popup {
    id: dialog
    objectName: "creditDialog"
    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    dim: true
    focus: true
    padding: 0
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnReleaseOutside
    background: Item {}
    readonly property bool compact: parent.width <= 620
    readonly property bool motion: Shell.theme.animationsEnabled
    readonly property int corner: compact ? 16 : 21
    width: Math.min(900, parent.width - (compact ? 20 : 36))
    height: Math.min(parent.height - (compact ? 24 : 48), body.implicitHeight + 2)

    property Item origin
    property rect anchorRect
    property var person: null
    property real reveal: 0
    property real caption: 0
    property bool returning: false

    function present(tile, face, entry) {
        if (visible) return
        origin = tile
        anchorRect = face.mapToItem(parent, 0, 0, face.width, face.height)
        person = entry
        returning = false
        caption = motion ? 0 : 1
        detailScroll.contentY = 0
        open()
        if (motion) captionIn.restart()
    }
    onOpened: closeButton.forceActiveFocus()
    onAboutToHide: {
        returning = true
        if (origin) anchorRect = origin.mapToItem(parent, 0, 0, origin.width, origin.height)
    }
    onClosed: {
        captionIn.stop()
        if (origin && origin.visible) origin.forceActiveFocus(Qt.OtherFocusReason)
        person = null
        origin = null
    }

    Overlay.modal: Rectangle {
        color: "#4d221b16"
        NumberAnimation on opacity {
            from: 0; to: 1; duration: dialog.motion ? 250 : 0
            easing.type: Easing.BezierSpline
            easing.bezierCurve: [0.25, 0.1, 0.25, 1, 1, 1]
        }
    }
    enter: Transition {
        NumberAnimation {
            target: dialog; property: "reveal"; from: 0; to: 1
            duration: dialog.motion ? 355 : 0
            easing.type: Easing.BezierSpline
            easing.bezierCurve: [0.22, 0.74, 0.2, 1, 1, 1]
        }
    }
    exit: Transition {
        NumberAnimation {
            target: dialog; property: "reveal"; to: 0
            duration: dialog.motion ? 245 : 0
            easing.type: Easing.BezierSpline
            easing.bezierCurve: [0.4, 0, 0.25, 1, 1, 1]
        }
    }
    SequentialAnimation {
        id: captionIn
        PauseAnimation { duration: 100 }
        NumberAnimation {
            target: dialog; property: "caption"; to: 1; duration: 210
            easing.type: Easing.BezierSpline
            easing.bezierCurve: [0, 0, 0.58, 1, 1, 1]
        }
    }
    component Copy: Text {
        width: parent.width
        color: "#222120"
        font.pixelSize: 16
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }
    component Rule: Rectangle {
        width: parent.width
        height: 1
        color: "#e5dfd9"
    }
    component SectionHeading: Copy {
        font.pixelSize: 18
        font.weight: Font.Bold
    }

    contentItem: Item {
        Rectangle {
            id: panel
            objectName: "creditPanel"
            width: parent.width
            height: parent.height
            color: "#ffffff"
            radius: dialog.corner
            border.color: "#e5dfd9"
            readonly property real travel: 1 - dialog.reveal
            readonly property rect start: dialog.anchorRect
            x: dialog.parent ? travel * (start.x + start.width / 2 - dialog.parent.width / 2) : 0
            y: dialog.parent ? travel * (start.y + start.height / 2 - dialog.parent.height / 2) : 0
            opacity: dialog.returning ? dialog.reveal : 0.45 + 0.55 * dialog.reveal
            transform: Scale {
                origin.x: panel.width / 2; origin.y: panel.height / 2
                xScale: dialog.reveal + panel.travel * Math.max(0.22, panel.start.width / panel.width)
                yScale: dialog.reveal + panel.travel * Math.max(0.28, panel.start.height / Math.max(1, panel.height))
            }
            CardShadow { anchors.fill: parent; cornerRadius: panel.radius }
            Flickable {
                id: detailScroll
                objectName: "creditDetailScroll"
                anchors.fill: parent
                anchors.margins: 1
                clip: true
                flickableDirection: Flickable.VerticalFlick
                boundsBehavior: Flickable.StopAtBounds
                contentWidth: width
                contentHeight: body.height
                ScrollBar.vertical: VScrollBar {}
                Loader {
                    id: body
                    width: detailScroll.width
                    active: !!dialog.person
                    sourceComponent: contents
                }
            }
            AbstractButton {
                id: closeButton
                objectName: "creditClose"
                width: 38; height: 38
                anchors.top: parent.top
                anchors.right: parent.right
                anchors.margins: dialog.compact ? 11 : 14
                Accessible.name: qsTr("关闭详情")
                hoverEnabled: true
                HoverHandler { cursorShape: Qt.PointingHandCursor }
                background: Rectangle {
                    radius: width / 2
                    color: closeButton.hovered ? "#f5eee6" : "#ffffff"
                    border.color: closeButton.visualFocus ? Shell.theme.accentPressed : "#dfd6cd"
                    Behavior on color { enabled: dialog.motion; ColorAnimation { duration: 180 } }
                    Repeater {
                        model: [45, -45]
                        Rectangle {
                            required property int modelData
                            anchors.centerIn: parent
                            width: 14; height: 1.6; radius: 1
                            rotation: modelData; color: "#352e27"; antialiasing: true
                        }
                    }
                }
                onClicked: dialog.close()
            }
        }
    }

    Component {
        id: contents
        Column {
            id: page
            readonly property var entry: dialog.person
            readonly property int pad: dialog.compact ? 18 : 28
            Item {
                width: page.width
                height: dialog.compact ? portrait.height + bio.height : Math.max(315, paragraphs.height + 91)
                Item {
                    id: portrait
                    width: dialog.compact ? parent.width : Math.round(parent.width * 0.51)
                    height: dialog.compact ? Math.min(dialog.parent.width * 0.6, 284) : parent.height
                    CreditPortrait {
                        objectName: "creditDetailArt"
                        anchors.fill: parent
                        person: page.entry
                        detail: true
                        corner: dialog.corner - 1
                        roundRight: dialog.compact
                    }
                    Rectangle {
                        anchors.bottom: parent.bottom
                        width: parent.width
                        height: parent.height * (dialog.compact ? 0.49 : 0.44)
                        gradient: Gradient {
                            GradientStop { position: 0; color: "#00ffffff" }
                            GradientStop { position: 0.24; color: "#42ffffff" }
                            GradientStop { position: 0.72; color: "#e6ffffff" }
                            GradientStop { position: 1; color: "#ffffff" }
                        }
                    }
                    Column {
                        x: dialog.compact ? 18 : 26
                        width: parent.width - x - 24
                        y: parent.height - height - (dialog.compact ? 9 : 12) + (1 - dialog.caption) * 5
                        opacity: dialog.caption
                        spacing: dialog.compact ? 5 : 7
                        Copy {
                            text: page.entry.name
                            readonly property real nameSize: Math.max(32, Math.min(62, dialog.parent.width * 0.059))
                            font.pixelSize: nameSize
                            font.weight: Font.Bold
                            font.letterSpacing: -nameSize * 0.055
                            fontSizeMode: Text.HorizontalFit
                            minimumPixelSize: 28
                            wrapMode: Text.NoWrap
                        }
                        Copy {
                            text: page.entry.role
                            font.pixelSize: 14; font.weight: Font.DemiBold
                            color: "#654932"
                        }
                    }
                }
                Rectangle {
                    id: bio
                    x: dialog.compact ? 0 : portrait.width
                    y: dialog.compact ? portrait.height : 0
                    width: parent.width - x
                    height: dialog.compact ? paragraphs.height + 34 : parent.height
                    color: "#fbf9f6"
                    topRightRadius: dialog.compact ? 0 : dialog.corner - 1
                    Column {
                        id: paragraphs
                        x: dialog.compact ? 18 : 32
                        y: dialog.compact ? 16 : 61 + (parent.height - 91 - height) / 2
                        width: parent.width - 2 * x
                        spacing: 10
                        Copy {
                            text: ["chatgpt", "dafeiyu"].includes(page.entry.id) ? qsTr("简介") : qsTr("个人简介")
                            font.pixelSize: 14; font.weight: Font.Bold
                            color: "#a84914"
                        }
                        Repeater {
                            model: page.entry.bio
                            Copy {
                                required property string modelData
                                text: modelData
                                lineHeightMode: Text.FixedHeight
                                lineHeight: 27
                            }
                        }
                    }
                }
            }
            Rule {}
            Item { width: 1; height: dialog.compact ? 18 : 24 }
            Column {
                x: page.pad
                width: parent.width - x * 2
                spacing: 10
                SectionHeading { text: qsTr("主要贡献") }
                GridLayout {
                    width: parent.width
                    columns: dialog.compact ? 1 : page.entry.contributions.length
                    columnSpacing: 17
                    rowSpacing: 10
                    uniformCellWidths: true
                    Repeater {
                        model: page.entry.contributions
                        delegate: Item {
                            id: contributionItem
                            required property var modelData
                            required property int index
                            readonly property bool indent: index > 0 && !dialog.compact
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.minimumWidth: 0
                            implicitHeight: contribution.height
                            Rectangle { visible: parent.indent; width: 1; height: parent.height; color: "#e5dfd9" }
                            Column {
                                id: contribution
                                x: parent.indent ? 16 : 0
                                width: parent.width - x
                                spacing: 3
                                Copy { text: contributionItem.modelData.title; font.weight: Font.Bold }
                                Copy {
                                    text: contributionItem.modelData.text
                                    color: "#645c55"; font.pixelSize: 15
                                    lineHeightMode: Text.FixedHeight; lineHeight: 23
                                }
                            }
                        }
                    }
                }
            }
            Column {
                visible: !!page.entry.easterEgg
                x: page.pad; width: parent.width - x * 2
                Item { width: 1; height: 20 }
                Rectangle {
                    width: parent.width; height: easter.height + 22
                    radius: 9; color: "#fff4ea"
                    Column {
                        id: easter
                        x: 14; y: 11; width: parent.width - 28; spacing: 3
                        Copy { text: page.entry.easterEgg?.title || ""; font.pixelSize: 14; font.weight: Font.Bold; color: "#a84914" }
                        Copy { text: page.entry.easterEgg?.text || ""; font.pixelSize: 15 }
                    }
                }
            }
            Column {
                visible: page.entry.links.length > 0
                x: page.pad; width: parent.width - x * 2
                Item { width: 1; height: dialog.compact ? 14 : 20 }
                Rule {}
                Item { width: 1; height: dialog.compact ? 13 : 16 }
                SectionHeading { text: qsTr("相关链接") }
                Item { width: 1; height: 10 }
                Flow {
                    width: parent.width; spacing: 9
                    Repeater {
                        model: page.entry.links
                        delegate: AbstractButton {
                            id: link
                            required property var modelData
                            text: modelData.label
                            horizontalPadding: 13
                            verticalPadding: 8
                            hoverEnabled: true
                            HoverHandler { cursorShape: Qt.PointingHandCursor }
                            contentItem: Text {
                                text: link.text
                                font.pixelSize: 15; font.weight: Font.DemiBold; color: "#222120"
                            }
                            background: Rectangle {
                                radius: 8
                                color: link.hovered ? "#fff4ea" : "#fcfbf9"
                                border.color: link.visualFocus ? Shell.theme.accentPressed : link.hovered ? "#e5bf9f" : "#e5dfd9"
                            }
                            onClicked: if (modelData.url.startsWith("https://")) Qt.openUrlExternally(modelData.url)
                        }
                    }
                }
            }
            Item { width: 1; height: dialog.compact ? 18 : 27 }
        }
    }
}
