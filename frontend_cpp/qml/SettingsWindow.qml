// Settings overlay shares the workspace and honors the controller's close guard.
import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

FocusScope {
    id: settingsWindow
    objectName: "settingsWindow"
    property var hostWindow
    property var previousFocus: null
    property Item entry: null
    property rect origin: Qt.rect(0, 0, 0, 0)
    property bool useCardOrigin: false
    property bool returning: false
    property real motionProgress: 1
    property bool transitioning: false
    readonly property rect destination: useCardOrigin ? origin
        : Qt.rect(width * 0.08, height * 0.09, width * 0.84, height * 0.82)
    readonly property real expansion: returning ? 1 - motionProgress : motionProgress

    // Prime geometry before showing the overlay; starting this clock before the
    // overlay has laid out can consume the whole visible motion on a busy frame.
    Timer {
        id: firstFrame
        interval: 32
        onTriggered: if (settingsWindow.visible && !settingsWindow.returning) {
            motion.restart()
            contentArrival.start()
        }
    }
    Timer {
        id: contentArrival
        interval: 80
        onTriggered: if (settingsWindow.visible && !settingsWindow.returning) editor.reveal(0)
    }
    visible: false
    focus: visible && !returning

    function updateOrigin() {
        origin = entry ? entry.mapToItem(settingsWindow, Qt.rect(0, 0, entry.width, entry.height))
                       : Qt.rect(0, 0, 0, 0)
        useCardOrigin = origin.width > 0 && origin.height > 0
    }
    function open() {
        if (visible) return
        previousFocus = hostWindow ? hostWindow.activeFocusItem : null
        updateOrigin()
        returning = false
        transitioning = Shell.theme.animationsEnabled
        motionProgress = transitioning ? 0 : 1
        editor.arrival = transitioning ? 0 : 1
        visible = true
        Shell.settings.reload()
        if (transitioning) firstFrame.restart()
        forceActiveFocus()
    }
    function requestClose() { if (!returning) editor.requestClose() }
    function finishClose() {
        const target = previousFocus
        previousFocus = null
        entry = null
        visible = false
        returning = false
        transitioning = false
        firstFrame.stop()
        contentArrival.stop()
        Qt.callLater(function() {
            if (!settingsWindow.visible && target && target.visible && target.enabled)
                target.forceActiveFocus()
        })
    }
    NumberAnimation {
        id: motion
        target: settingsWindow; property: "motionProgress"
        from: 0; to: 1
        duration: settingsWindow.returning ? 500 : 310
        easing.type: Easing.BezierSpline
        easing.bezierCurve: settingsWindow.returning ? [0.35, 0, 0.25, 1, 1, 1] : [0.22, 0.78, 0.2, 1, 1, 1]
        onFinished: {
            if (settingsWindow.returning) settingsWindow.finishClose()
            else settingsWindow.transitioning = false
        }
    }
    Item {
        id: panel
        x: settingsWindow.destination.x * (1 - settingsWindow.expansion)
        y: settingsWindow.destination.y * (1 - settingsWindow.expansion)
        width: settingsWindow.destination.width + (settingsWindow.width - settingsWindow.destination.width) * settingsWindow.expansion
        height: settingsWindow.destination.height + (settingsWindow.height - settingsWindow.destination.height) * settingsWindow.expansion
        clip: settingsWindow.transitioning
        opacity: settingsWindow.returning
            ? Math.min(1, settingsWindow.expansion * 2.1)
            : settingsWindow.useCardOrigin ? 1 : settingsWindow.motionProgress
        Rectangle { anchors.fill: parent; color: Shell.theme.bg }
        SettingsEditor {
            id: editor
            x: -panel.x; y: -panel.y
            width: settingsWindow.width; height: settingsWindow.height
            opacity: settingsWindow.returning ? Math.max(0, 1 - settingsWindow.motionProgress / 0.52)
                : settingsWindow.useCardOrigin && settingsWindow.transitioning ? settingsWindow.motionProgress : 1
            enabled: !settingsWindow.returning
        }
        Rectangle {
            anchors.fill: parent
            radius: 13 * (1 - settingsWindow.expansion)
            color: "transparent"
            border.width: 1
            border.color: Shell.theme.borderStrong
            opacity: 1 - settingsWindow.expansion
            visible: settingsWindow.transitioning
            enabled: false
        }
    }
    Shortcut {
        sequence: "Escape"
        enabled: settingsWindow.visible && !settingsWindow.returning && !editor.hasOpenSubdialog
        onActivated: settingsWindow.requestClose()
    }
    Connections {
        target: Shell.settings
        function onCloseRequested() {
            if (!settingsWindow.visible || settingsWindow.returning) return
            if (!Shell.theme.animationsEnabled) { settingsWindow.finishClose(); return }
            firstFrame.stop()
            contentArrival.stop()
            motion.stop()
            if (settingsWindow.useCardOrigin) settingsWindow.updateOrigin()
            settingsWindow.returning = true
            settingsWindow.transitioning = true
            settingsWindow.motionProgress = 0
            motion.restart()
        }
    }
}
