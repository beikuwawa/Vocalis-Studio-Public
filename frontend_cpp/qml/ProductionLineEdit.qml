import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

TextArea {
    id: draft
    required property var controller
    required property string draftKey
    property bool choosingLyrics: false
    property bool patchDesk: false
    property bool killEffect: false
    readOnly: draft.killEffect || !draft.controller.canFocusTextRow || draft.controller.textWritePending
    property bool syncing: false
    property string owner: ""
    leftPadding: Shell.theme.spaceSm
    rightPadding: Shell.theme.spaceSm
    topPadding: Shell.theme.spaceSm
    bottomPadding: Shell.theme.spaceSm
    clip: true
    color: Shell.theme.text
    font.pixelSize: Shell.theme.fontBody
    selectionColor: Shell.theme.tint
    selectedTextColor: Shell.theme.text
    wrapMode: TextEdit.Wrap
    background: Rectangle {
        color: Shell.theme.surfaceAlt
        border.color: draft.activeFocus ? Shell.theme.accent : Shell.theme.border
        radius: Shell.theme.radiusMd
    }
    function syncText() {
        syncing = true
        owner = draft.draftKey
        const value = owner ? draft.controller.textDraft : ""
        if (text !== value) text = value
        syncing = false
    }
    Component.onCompleted: syncText()
    onDraftKeyChanged: if (controller) syncText()
    Connections { target: draft.controller; function onTextChanged() { draft.syncText() } }
    onTextChanged: if (!syncing && activeFocus && !readOnly && owner && owner === draft.draftKey)
                       draft.controller.setTextDraft(text)
    onActiveFocusChanged: {
        if (!draft.patchDesk && !activeFocus && owner && owner === draft.draftKey && draft.controller.canSaveText
                && !draft.choosingLyrics && !draft.controller.lyricsPickerVisible
                && !draft.controller.lyricsSwitchConfirmVisible) draft.controller.saveText()
    }
}
