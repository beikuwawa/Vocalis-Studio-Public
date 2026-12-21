import QtQuick
import Vocalis 1.0

Item {
    id: mark
    implicitWidth: 96
    implicitHeight: 96
    property color ink: Shell.theme.accent
    property real leftProgress: 0
    property real rightProgress: 0
    property real dotProgress: 0
    property real scanProgress: 0
    readonly property var entryCurve: [0.22, 0.78, 0.2, 1, 1, 1]
    signal presentationFinished()
    Accessible.ignored: true
    clip: true

    function play() { assembly.start() }
    function showComplete() {
        leftProgress = 1
        rightProgress = 1
        dotProgress = 1
        scanProgress = 1
        presentationFinished()
    }

    Repeater {
        model: 3
        delegate: Canvas {
            id: piece
            required property int index
            readonly property real plateSize: Math.min(mark.width, mark.height)
            readonly property real progress: index === 0 ? mark.leftProgress
                                             : index === 1 ? mark.rightProgress : mark.dotProgress
            width: plateSize
            height: width
            x: (mark.width - width) / 2
            y: (mark.height - height) / 2
            opacity: progress
            transform: [
                Translate {
                    x: piece.index === 2 ? 0 : (piece.index === 0 ? -13 : 13) * (1 - piece.progress)
                    y: piece.index === 2 ? 0 : (piece.index === 0 ? 7 : -7) * (1 - piece.progress)
                },
                Scale {
                    origin.x: piece.width * 27 / 96
                    origin.y: piece.height * 66 / 96
                    xScale: piece.index === 2 ? 0.25 + 0.75 * piece.progress : 1
                    yScale: xScale
                }
            ]
            onWidthChanged: requestPaint()
            Connections { target: mark; function onInkChanged() { piece.requestPaint() } }
            onPaint: {
                const ctx = getContext("2d")
                ctx.reset()
                ctx.scale(width / 96, height / 96)
                ctx.fillStyle = mark.ink
                ctx.beginPath()
                if (index === 0) {
                    ctx.moveTo(10, 23); ctx.lineTo(25, 23); ctx.lineTo(48, 62)
                    ctx.lineTo(60, 42); ctx.lineTo(76, 42); ctx.lineTo(48, 86)
                    ctx.closePath()
                } else if (index === 1) {
                    ctx.moveTo(63, 23); ctx.lineTo(86, 23); ctx.lineTo(77, 38)
                    ctx.lineTo(64, 38); ctx.lineTo(54, 54); ctx.lineTo(47, 41)
                    ctx.lineTo(58, 23); ctx.closePath()
                } else {
                    ctx.arc(27, 66, 4, 0, Math.PI * 2)
                }
                ctx.fill()
            }
        }
    }

    Rectangle {
        width: parent.width
        height: parent.height * 0.09
        y: parent.height * (0.23 + 0.39 * mark.scanProgress)
        opacity: 0.29 * Math.min(mark.scanProgress / 0.35, (1 - mark.scanProgress) / 0.65)
        visible: opacity > 0
        gradient: Gradient {
            GradientStop { position: 0; color: "transparent" }
            GradientStop { position: 0.56; color: mark.ink }
            GradientStop { position: 1; color: "transparent" }
        }
    }

    // Hold the assembled mark for 180 ms after the 1470 ms scan sequence.
    ParallelAnimation {
        id: assembly
        onFinished: mark.presentationFinished()
        PauseAnimation { duration: 1650 }
        SequentialAnimation {
            PauseAnimation { duration: 120 }
            NumberAnimation { target: mark; property: "leftProgress"; from: 0; to: 1; duration: 700; easing.type: Easing.BezierSpline; easing.bezierCurve: mark.entryCurve }
        }
        SequentialAnimation {
            PauseAnimation { duration: 220 }
            NumberAnimation { target: mark; property: "rightProgress"; from: 0; to: 1; duration: 700; easing.type: Easing.BezierSpline; easing.bezierCurve: mark.entryCurve }
        }
        SequentialAnimation {
            PauseAnimation { duration: 790 }
            NumberAnimation { target: mark; property: "dotProgress"; from: 0; to: 1; duration: 460; easing.type: Easing.BezierSpline; easing.bezierCurve: mark.entryCurve }
        }
        SequentialAnimation {
            PauseAnimation { duration: 750 }
            NumberAnimation { target: mark; property: "scanProgress"; from: 0; to: 1; duration: 720; easing.type: Easing.BezierSpline; easing.bezierCurve: mark.entryCurve }
        }
    }
}
