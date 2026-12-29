pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Popup {
    id: dialog
    required property var controller
    readonly property var batch: controller.batchState
    readonly property bool resultsReady: batch.status === "ready"
    readonly property bool keeping: !!batch.current_track && controller.batchSelection === batch.current_track.number
    readonly property var candidates: resultsReady || controller.batchAdopting ? batch.candidates || [] : []

    objectName: visible ? "productionBatchDialog" : ""
    parent: Overlay.overlay
    anchors.centerIn: parent
    visible: !!batch.batch_id
    width: Math.min(620, parent ? parent.width - 32 : 620)
    height: Math.min(layout.implicitHeight + topPadding + bottomPadding, parent ? parent.height - 32 : 540)
    padding: Shell.theme.spaceLg
    modal: true
    focus: true
    closePolicy: Popup.NoAutoClose

    function label(key, params) {
        return I18n.language ? I18n.text("production.batch." + key, params || {}) : ""
    }

    ButtonGroup { id: selectionGroup }
    Shortcut {
        sequence: "Escape"
        enabled: dialog.visible && !dialog.controller.batchAdopting
        onActivated: dialog.controller.cancelBatchGeneration()
    }
    background: Rectangle {
        color: Shell.theme.surface
        radius: Shell.theme.radiusLg
        border.color: Shell.theme.borderStrong
    }

    component ComparisonRow: Rectangle {
        id: candidate
        required property var modelData
        readonly property int number: modelData.number || 0
        readonly property bool current: number < 0
        readonly property bool playing: dialog.controller.batchPlaying === number
        readonly property bool scored: typeof modelData.score === "number" && Number.isFinite(modelData.score)
        objectName: current ? "productionBatchCurrent" : "productionBatchCandidate:" + number
        implicitHeight: Math.max(42, candidateRow.implicitHeight + 8)
        radius: Shell.theme.radiusMd
        color: dialog.controller.batchSelection === number ? Shell.theme.tint : current ? Shell.theme.surfaceAlt : Shell.theme.surface
        border.color: dialog.controller.batchSelection === number ? Shell.theme.accent : Shell.theme.border

        RowLayout {
            id: candidateRow
            anchors.fill: parent
            anchors.leftMargin: Shell.theme.spaceSm
            anchors.rightMargin: Shell.theme.spaceSm
            spacing: width < 420 ? Shell.theme.spaceXs : Shell.theme.spaceMd

            RadioButton {
                objectName: "productionBatchSelect:" + candidate.number
                text: candidate.current ? dialog.label("current") : dialog.label("candidate", {number: candidate.number})
                checked: dialog.controller.batchSelection === candidate.number
                ButtonGroup.group: selectionGroup
                enabled: !dialog.controller.batchAdopting
                onClicked: dialog.controller.selectBatchCandidate(candidate.number)
            }
            FxButton {
                objectName: "productionBatchPlay:" + candidate.number
                compact: true
                label: dialog.label(candidate.playing ? "stop" : "play")
                enabled: !dialog.controller.batchAdopting
                onActivated: dialog.controller.playBatchCandidate(candidate.number)
            }
            Text {
                text: dialog.label("duration", {seconds: ((candidate.modelData.duration_ms || 0) / 1000).toFixed(2)})
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
            }
            Item { Layout.fillWidth: true }
            Text {
                text: candidate.scored
                      ? dialog.label("similarity", {score: candidate.modelData.score.toFixed(3)})
                      : dialog.label("unscored")
                color: candidate.scored ? Shell.theme.accentText : Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
            }
        }
    }

    contentItem: ColumnLayout {
        id: layout
        spacing: Shell.theme.spaceSm

        Text {
            Layout.fillWidth: true
            text: dialog.label("title")
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontSubtitle
            font.weight: Font.DemiBold
        }
        Text {
            Layout.fillWidth: true
            text: dialog.batch.filename || ""
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            elide: Text.ElideMiddle
        }
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: line.implicitHeight + 2 * Shell.theme.spaceSm
            color: Shell.theme.surfaceAlt
            radius: Shell.theme.radiusMd
            Text {
                id: line
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: Shell.theme.spaceSm
                text: dialog.batch.text || ""
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontBody
                wrapMode: Text.Wrap
                maximumLineCount: 4
                elide: Text.ElideRight
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm
            Text {
                objectName: "productionBatchProgressText"
                text: dialog.label("progress", {completed: dialog.batch.completed || 0,
                                                requested: dialog.batch.requested || 0})
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
            }
            Text {
                Layout.fillWidth: true
                text: dialog.batch.status === "scoring" ? dialog.label("scoring")
                    : dialog.batch.failed > 0 ? dialog.label("failures", {count: dialog.batch.failed}) : ""
                horizontalAlignment: Text.AlignRight
                color: dialog.batch.failed > 0 ? Shell.theme.warning : Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
            }
        }
        ProgressBar {
            id: progress
            Layout.fillWidth: true
            from: 0
            to: Math.max(1, dialog.batch.requested || 0)
            value: dialog.batch.completed || 0
            background: Rectangle {
                implicitHeight: 5
                color: Shell.theme.surfaceAlt
                radius: height / 2
            }
            contentItem: Item {
                Rectangle {
                    width: parent.width * progress.visualPosition
                    height: parent.height
                    color: Shell.theme.accent
                    radius: height / 2
                }
            }
        }
        ComparisonRow {
            Layout.fillWidth: true
            visible: !!dialog.batch.current_track && (dialog.resultsReady || dialog.controller.batchAdopting)
            modelData: dialog.batch.current_track || ({})
        }
        ListView {
            id: results
            objectName: "productionBatchResults"
            visible: count > 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.preferredHeight: Math.min(328, contentHeight)
            Layout.minimumHeight: 48
            clip: true
            spacing: Shell.theme.spaceXs
            boundsBehavior: Flickable.StopAtBounds
            model: dialog.candidates
            ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded; compact: true }
            delegate: ComparisonRow {
                width: results.width - (results.contentHeight > results.height ? 10 : 0)
            }
        }
        Text {
            Layout.fillWidth: true
            visible: dialog.resultsReady && !!dialog.batch.scoring_backend
            text: dialog.label("score_hint")
            color: Shell.theme.textSecondary
            wrapMode: Text.Wrap
            font.pixelSize: Shell.theme.fontCaption
        }
        Text {
            Layout.fillWidth: true
            visible: text !== ""
            text: dialog.controller.batchError
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            maximumLineCount: 3
            elide: Text.ElideRight
            color: Shell.theme.warning
            font.pixelSize: Shell.theme.fontCaption
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm
            Item { Layout.fillWidth: true }
            FxButton {
                objectName: "productionBatchCancel"
                label: I18n.language ? I18n.text("common.cancel") : ""
                enabled: !dialog.controller.batchAdopting
                onActivated: dialog.controller.cancelBatchGeneration()
            }
            PrimaryButton {
                objectName: "productionBatchAdopt"
                label: dialog.label(dialog.keeping ? "keep" : "adopt")
                enabled: dialog.resultsReady && (dialog.keeping || dialog.controller.batchSelection > 0)
                         && !dialog.controller.batchAdopting
                onActivated: {
                    if (dialog.keeping) dialog.controller.cancelBatchGeneration()
                    else dialog.controller.adoptBatchCandidate()
                }
            }
        }
    }
}
