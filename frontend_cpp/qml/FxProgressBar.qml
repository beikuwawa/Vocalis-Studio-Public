import QtQuick
import QtQuick.Templates as T
import Vocalis 1.0

T.ProgressBar {
    id: meter
    property bool active: true
    readonly property real displayedFraction: fill.fraction
    readonly property bool waitingAnimated: active && visible && indeterminate && Shell.theme.animationsEnabled

    implicitWidth: 180
    implicitHeight: Math.max(16, Math.ceil(labelMetrics.height))
    padding: 0
    TextMetrics {
        id: labelMetrics
        font.pixelSize: Shell.theme.fontCaption
        text: "100%"
    }

    function updateFill(animate) {
        if (!fill || !advance) return
        advance.stop()
        const next = meter.active && !meter.indeterminate ? meter.position : 0
        if (animate && meter.visible && Shell.theme.animationsEnabled && next > fill.fraction) {
            advance.from = fill.fraction
            advance.to = next
            advance.start()
        } else {
            fill.fraction = next
        }
    }
    onPositionChanged: updateFill(true)
    onActiveChanged: updateFill(false)
    onIndeterminateChanged: updateFill(false)
    onVisibleChanged: updateFill(false)
    Component.onCompleted: updateFill(false)

    contentItem: Item {
        visible: meter.active
        Rectangle {
            id: track
            objectName: "progressTrack"
            anchors.left: parent.left
            anchors.right: percent.left
            anchors.rightMargin: Shell.theme.spaceSm
            anchors.verticalCenter: parent.verticalCenter
            height: 5
            radius: height / 2
            color: Shell.theme.border
            Rectangle {
                id: fill
                property real fraction: 0
                visible: !meter.indeterminate
                width: track.width * fraction
                height: track.height
                radius: height / 2
                color: Shell.theme.accent
                NumberAnimation {
                    id: advance
                    target: fill
                    property: "fraction"
                    duration: Shell.theme.durationFast
                    easing.type: Easing.OutCubic
                }
            }
            Rectangle {
                id: band
                objectName: "progressBand"
                property real phase: 0
                readonly property color tint: Shell.theme.accent
                visible: meter.indeterminate
                width: Math.min(68, track.width * 0.25)
                height: track.height
                x: (track.width - width) * (meter.waitingAnimated ? phase : 0.5)
                radius: height / 2
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0; color: Qt.rgba(band.tint.r, band.tint.g, band.tint.b, 0.15) }
                    GradientStop { position: 0.5; color: band.tint }
                    GradientStop { position: 1; color: Qt.rgba(band.tint.r, band.tint.g, band.tint.b, 0.15) }
                }
                SequentialAnimation on phase {
                    running: meter.waitingAnimated
                    loops: Animation.Infinite
                    NumberAnimation { from: 0; to: 1; duration: 1500; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 1; to: 0; duration: 1500; easing.type: Easing.InOutSine }
                }
            }
        }
        Text {
            id: percent
            objectName: "progressPercent"
            width: Math.ceil(labelMetrics.advanceWidth) + 2
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            horizontalAlignment: Text.AlignRight
            visible: !meter.indeterminate
            text: visible ? Math.floor(meter.position * 100) + "%" : ""
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
        }
    }
}
