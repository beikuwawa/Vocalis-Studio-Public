import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

ColumnLayout {
    id: form
    property var engines: []
    property string engine: ""
    property var speakers: []
    property var versions: []
    property string versionHint: ""
    readonly property real selectorWidth: Math.min(214, width * 0.56)
    property bool busy: false
    property string focusSpeakerId: ""
    signal versionChosen(string speakerId, string version, string previousVersion)
    signal focusRequested(var selector)
    spacing: 7

    component VersionPicker: FxComboBox {
        required property string speakerId
        required property string speakerName
        required property string selectedVersion
        required property var versions
        objectName: "projectTtsVersion_" + speakerId
        model: versions.map(version => version === "v2ProPlus" ? "v2ProPlus (v2PP)" : version)
        currentIndex: versions.indexOf(selectedVersion)
        label: currentIndex >= 0 ? model[currentIndex] : selectedVersion
        accessibleName: speakerName + " · " + I18n.text("project.tts.version")
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 10
        Text {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: I18n.text("project.tts.engine")
            font.pixelSize: Shell.theme.fontBody
            wrapMode: Text.WordWrap
            color: Shell.theme.text
        }
        FxComboBox {
            objectName: "projectTtsEngine"
            Layout.preferredWidth: form.selectorWidth
            model: form.engines.map(row => row.name)
            currentIndex: form.engines.findIndex(row => row.id === form.engine)
            label: currentIndex >= 0 ? model[currentIndex]
                   : form.busy ? "…" : I18n.text("project.tts.no_source")
            enabled: form.engines.length > 0 && !form.busy
            accessibleName: I18n.text("project.tts.engine")
        }
    }
    Text {
        visible: form.engine.length > 0
        Layout.topMargin: 6
        text: I18n.text("project.tts.version")
        font.pixelSize: Shell.theme.fontBody
        font.weight: Font.DemiBold
        color: Shell.theme.text
    }
    Text {
        objectName: "projectTtsVersionHint"
        visible: form.engine.length > 0 && text.length > 0
        Layout.fillWidth: true
        text: form.versionHint
        textFormat: Text.PlainText
        font.pixelSize: 12
        color: Shell.theme.textSecondary
        wrapMode: Text.WordWrap
    }
    Repeater {
        model: form.engine.length > 0 ? form.speakers : []
        delegate: RowLayout {
            id: speaker
            required property var modelData
            required property int index
            readonly property string displayName: modelData.name || I18n.text("project.wizard.speaker.placeholder", {value0: index + 1})
            Layout.fillWidth: true
            spacing: 10
            Text {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: speaker.displayName
                textFormat: Text.PlainText
                font.pixelSize: Shell.theme.fontBody
                elide: Text.ElideRight
                color: Shell.theme.text
                HoverHandler { id: nameHover }
                ToolTip.visible: truncated && nameHover.hovered
                ToolTip.text: speaker.displayName
                ToolTip.delay: 450
            }
            VersionPicker {
                id: versionSelector
                speakerId: speaker.modelData.id
                speakerName: speaker.displayName
                selectedVersion: speaker.modelData.version
                versions: form.versions
                Layout.preferredWidth: form.selectorWidth
                enabled: form.engines.length > 0 && !form.busy
                onActivated: function(index) {
                    form.versionChosen(speaker.modelData.id, form.versions[index], speaker.modelData.version)
                }
                function focusIfRequested() {
                    if (visible && enabled && form.focusSpeakerId && form.focusSpeakerId === speaker.modelData.id) {
                        forceActiveFocus(Qt.OtherFocusReason)
                        form.focusRequested(versionSelector)
                    }
                }
                Component.onCompleted: Qt.callLater(focusIfRequested)
                Connections {
                    target: form
                    function onFocusSpeakerIdChanged() { Qt.callLater(versionSelector.focusIfRequested) }
                    function onBusyChanged() { if (!form.busy) Qt.callLater(versionSelector.focusIfRequested) }
                }
            }
        }
    }
}
