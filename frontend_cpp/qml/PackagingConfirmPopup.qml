// 校对打包确认弹窗（同步素材 / 空战分配 / 外部成品 / 陆战缺项）
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Popup {
    id: confirmation
        objectName: "projectPackagingConfirm"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(760, (parent ? parent.width : 808) - 48)
        height: Math.min(Shell.pack.confirmIsLandMissing
                         ? contentItem.implicitHeight + topPadding + bottomPadding : 600,
                         (parent ? parent.height : 648) - 48)
        visible: Shell.pack.confirmVisible
        modal: true; dim: true; focus: true
        padding: 18
        closePolicy: Popup.CloseOnEscape
        enter: Transition {
            ParallelAnimation {
                NumberAnimation {
                    property: "opacity"; from: 0; to: 1
                    duration: Shell.theme.animationsEnabled ? Shell.theme.durationFast : 0
                    easing.bezierCurve: Shell.theme.curveEnter
                }
                NumberAnimation {
                    property: "scale"; from: 0.985; to: 1
                    duration: Shell.theme.animationsEnabled ? Shell.theme.durationFast : 0
                    easing.bezierCurve: Shell.theme.curveEnter
                }
            }
        }
        exit: Transition {
            NumberAnimation {
                property: "opacity"; from: 1; to: 0
                duration: Shell.theme.animationsEnabled ? Shell.theme.durationExitFast : 0
                easing.bezierCurve: Shell.theme.curveExit
            }
        }
        onOpened: cancelButton.forceActiveFocus()
        onClosed: Shell.pack.cancelConfirm()
        background: Rectangle { radius: Shell.theme.radiusLg; color: Shell.theme.surface; border.width: 1; border.color: Shell.theme.border }
        contentItem: ColumnLayout {
            spacing: 12
            CardTitle { text: Shell.pack.confirmTitle }
            Note { text: Shell.pack.confirmText }
            Note { text: Shell.pack.confirmSummary }
            ScrollView {
                id: confirmScroll
                visible: !Shell.pack.confirmIsLandMissing
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                TextArea {
                    width: confirmScroll.availableWidth
                    text: Shell.pack.confirmDetailsText
                    textFormat: TextEdit.PlainText
                    readOnly: true; selectByMouse: true
                    wrapMode: TextEdit.WrapAnywhere
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontCaption
                }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Note { text: Shell.pack.confirmPageText }
                FxButton { compact: true; label: "‹"; visible: Shell.pack.confirmPageText !== ""; enabled: Shell.pack.confirmCanPrev; onActivated: Shell.pack.previousConfirmDetails() }
                FxButton { compact: true; label: "›"; visible: Shell.pack.confirmPageText !== ""; enabled: Shell.pack.confirmCanNext; onActivated: Shell.pack.nextConfirmDetails() }
                Item { visible: Shell.pack.confirmIsLandMissing; Layout.fillWidth: true }
                FxButton {
                    id: cancelButton
                    objectName: "packConfirmCancel"
                    label: Shell.pack.confirmCancelText
                    onActivated: Shell.pack.cancelConfirm()
                }
                FxButton {
                    objectName: "packLandMissingEmpty"
                    visible: Shell.pack.confirmIsLandMissing
                    label: Shell.pack.confirmEmptyText
                    onActivated: Shell.pack.acceptLandMissingEmpty()
                }
                PrimaryButton { label: Shell.pack.confirmAcceptText; enabled: Shell.pack.confirmCanAccept; onActivated: Shell.pack.acceptConfirm() }
            }
        }
    
    component CardTitle: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.text
        font.pixelSize: Shell.theme.fontSubtitle
        font.weight: Font.DemiBold
        wrapMode: Text.Wrap
    }
    component Note: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        wrapMode: Text.Wrap
        lineHeight: 1.4
    }
}
