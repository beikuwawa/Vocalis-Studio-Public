pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

AbstractButton {
    id: card
    required property int cardIndex
    readonly property bool primary: cardIndex === 0
    readonly property string sectionKey: ["voice", "remix", "patch", "music"][cardIndex]
    readonly property string titleText: I18n.language !== "" ? I18n.text("module.tools." + sectionKey + ".title") : ""
    readonly property string descriptionText: I18n.language !== "" ? I18n.text("module.tools." + sectionKey + ".description") : ""
    readonly property alias titleItem: heading
    readonly property color titleColor: primary ? "#faf7f0" : Shell.theme.text
    readonly property color surfaceColor: face.color
    readonly property color inkAccent: primary ? Qt.lighter(Shell.theme.accent, 1.48) : Shell.theme.accentText
    readonly property real inset: primary ? Math.max(20, Math.min(30, width * 0.048)) : 16
    readonly property bool showDiagram: !primary && width >= 350
    property bool returnHeld: false
    objectName: "moduleToolCard" + cardIndex
    implicitHeight: primary ? 352 : 112
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    padding: 0
    text: titleText
    Accessible.name: titleText
    Accessible.description: descriptionText
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    // Space already belongs to AbstractButton. Add desktop Enter with the same click signal.
    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
            card.returnHeld = true
            event.accepted = true
        }
    }
    Keys.onReleased: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
            event.accepted = true
            if (event.isAutoRepeat) return
            const activate = card.returnHeld
            card.returnHeld = false
            if (activate) card.clicked()
        }
    }
    onActiveFocusChanged: if (!activeFocus) returnHeld = false

    background: Rectangle {
        id: face
        readonly property bool pressed: card.down || card.returnHeld
        radius: Shell.theme.radiusLg
        color: card.primary
               ? (pressed ? "#37312b" : card.hovered ? "#302d28" : "#292722")
               : (pressed ? Shell.theme.tint : card.hovered ? Shell.theme.elevated : Shell.theme.surface)
        border.width: card.visualFocus ? 2 : 1
        border.color: card.visualFocus ? Shell.theme.focusRing
                    : pressed || card.hovered ? Shell.theme.accent
                    : card.primary ? "#38342e" : Shell.theme.border
        Behavior on color { enabled: Shell.theme.animationsEnabled; ColorAnimation { duration: Shell.theme.durationFast } }
        Behavior on border.color { enabled: Shell.theme.animationsEnabled; ColorAnimation { duration: Shell.theme.durationFast } }
    }

    contentItem: Item {
        Text {
            x: card.inset
            y: card.inset
            visible: card.primary
            text: "01 / VOICE"
            color: card.inkAccent
            font.family: "Consolas"
            font.pixelSize: 12
            font.weight: Font.DemiBold
            font.letterSpacing: 1
        }
        Item {
            id: scope
            visible: card.primary
            x: Math.max(card.inset, Math.round(parent.width * 0.22))
            width: Math.max(0, parent.width - x - card.inset)
            y: Math.round(parent.height * 0.095) + 5
            height: Math.min(198, Math.max(0, captions.y - y - 12))
            // 78,352 mono PCM samples at 22,050 Hz from the original demonstration utterance
            // “语音工作台，导入音频。” Each of 1,080 image columns spans a bin's signed min/max.
            readonly property real seconds: 78352 / 22050
            readonly property real plotBottom: Math.max(0, height - 18)

            Rectangle {
                width: parent.width
                height: scope.plotBottom
                color: "#23231f"
                radius: 3
            }
            Repeater {
                model: 5
                Rectangle {
                    required property int index
                    width: scope.width
                    height: 1
                    y: Math.round((scope.plotBottom - 1) * index / 4)
                    color: index === 2 ? "#65695a" : "#373932"
                }
            }
            Repeater {
                model: 8
                Item {
                    required property int index
                    x: Math.round(scope.width * index * 0.5 / scope.seconds)
                    height: scope.height
                    width: 1
                    Rectangle { width: 1; height: scope.plotBottom; color: "#343630" }
                    Text {
                        visible: index % 2 === 0
                        x: index === 0 ? 0 : -width / 2
                        y: scope.plotBottom + 3
                        text: "0:0" + index / 2
                        font.family: "Consolas"
                        font.pixelSize: 11
                        color: "#adafa0"
                    }
                }
            }
            Rectangle {
                x: Math.round(scope.width * 0.40)
                width: Math.round(scope.width * 0.23)
                height: scope.plotBottom
                color: "#1eb4c2a2"
            }
            Image {
                width: scope.width
                height: scope.plotBottom * 0.83
                y: (scope.plotBottom - height) / 2
                source: card.primary ? "qrc:/assets/tools-voice-envelope.png" : ""
                fillMode: Image.Stretch
                smooth: true
                mipmap: true
            }
            Rectangle {
                x: Math.round(scope.width * 0.63)
                width: 1.5
                height: scope.plotBottom
                color: card.inkAccent
            }
        }
        Canvas {
            id: diagram
            visible: card.showDiagram && card.cardIndex !== 1
            width: card.showDiagram ? Math.min(128, parent.width * 0.21) : 0
            height: Math.min(parent.height - 24, width * 0.61)
            anchors.verticalCenter: parent.verticalCenter
            anchors.right: enterArrow.left
            anchors.rightMargin: 10
            readonly property color grid: Shell.theme.border
            readonly property color ink: Shell.theme.borderStrong
            readonly property color marker: Shell.theme.accent
            onGridChanged: requestPaint()
            onInkChanged: requestPaint()
            onMarkerChanged: requestPaint()
            onPaint: {
                if (!visible || width < 1 || height < 1) return
                const ctx = getContext("2d")
                ctx.reset()
                ctx.scale(width / 128, height / 76)
                function line(points) {
                    ctx.beginPath()
                    ctx.moveTo(points[0], points[1])
                    for (let i = 2; i < points.length; i += 2)
                        ctx.lineTo(points[i], points[i + 1])
                    ctx.stroke()
                }
                ctx.strokeStyle = grid
                ctx.lineWidth = 0.8
                for (const x of [12, 110]) line([x, 0, x, 76])
                for (const y of [6, 38, 70]) line([0, y, 128, y])
                ctx.strokeStyle = ink
                ctx.lineWidth = 1.6
                let markerX, markerY
                if (card.cardIndex === 2) {
                    line([0, 57, 128, 57])
                    line([10, 57, 10, 38, 46, 23, 80, 38, 114, 19, 114, 57])
                    line([0, 31, 128, 31])
                    line([48, 31, 48, 57])
                    markerX = 80; markerY = 38
                } else {
                    for (const y of [16, 32, 48, 64]) line([0, y, 118, y])
                    line([30, 52, 30, 23, 64, 15, 64, 48])
                    line([74, 50, 74, 30, 99, 23, 99, 45])
                    markerX = 64; markerY = 15
                }
                ctx.strokeStyle = marker
                ctx.beginPath()
                ctx.arc(markerX, markerY, 3, 0, Math.PI * 2)
                ctx.stroke()
            }
        }
        Image {
            anchors.fill: diagram
            visible: card.showDiagram && card.cardIndex === 1
            source: card.cardIndex === 1 ? "qrc:/assets/wave-remix-logo.svg" : ""
            fillMode: Image.PreserveAspectFit
            smooth: true
            mipmap: true
        }
        Text {
            id: enterArrow
            visible: !card.primary
            anchors.right: parent.right
            anchors.rightMargin: card.inset
            anchors.verticalCenter: parent.verticalCenter
            text: "→"
            color: card.inkAccent
            font.pixelSize: 19
        }
        Column {
            id: captions
            x: card.inset
            width: card.primary ? parent.width - 2 * card.inset
                                : (card.showDiagram ? diagram.x : enterArrow.x) - x - 8
            y: card.primary ? parent.height - height - card.inset : (parent.height - height) / 2
            spacing: card.primary ? 5 : 3
            Text {
                visible: !card.primary
                text: ["", "02 / WAVE", "03 / PATCH", "04 / MUSIC"][card.cardIndex]
                color: card.inkAccent
                font.family: "Consolas"
                font.pixelSize: 11
                font.weight: Font.DemiBold
                font.letterSpacing: 0.8
            }
            Text {
                id: heading
                width: parent.width
                text: card.titleText
                color: card.titleColor
                font.pixelSize: card.primary ? 22 : 20
                font.weight: Font.Bold
                fontSizeMode: Text.HorizontalFit
                // HorizontalFit 会缩放字号，minimumPixelSize 是硬下限；28 会把标题重新抬到展示级
                minimumPixelSize: card.primary ? 18 : 15
                elide: Text.ElideRight
            }
            Text {
                width: parent.width
                text: card.descriptionText
                color: card.primary ? "#ded8cc" : Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontBody
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
            Text {
                visible: card.primary
                topPadding: 5
                text: (I18n.language !== "" ? I18n.text("module.tools.enter") : "") + "  →"
                color: card.inkAccent
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.DemiBold
            }
        }
    }
}
