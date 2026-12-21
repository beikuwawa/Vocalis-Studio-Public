import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import QtQuick.Controls.Basic
import QtQuick.Dialogs as Dialogs
import Vocalis 1.0

Window {
    id: win
    objectName: "videoDownloadWindow"
    required property Window hostWindow
    transientParent: hostWindow
    flags: Qt.Tool | Qt.FramelessWindowHint
    modality: Qt.NonModal
    visible: false
    width: 480
    height: 420
    minimumWidth: 480
    minimumHeight: 420
    color: "transparent"
    title: t("video.download.title")
    readonly property var api: Shell.videoDownload
    readonly property var qualityCodes: ["480p", "720p", "1080p", "best"]
    property string urlText: ""
    property string cookieText: ""
    property string pythonDraft: ""
    property int qualityIndex: 0
    property bool mergeMp4: true
    property bool firstOpen: true

    function t(key, params) {
        return I18n.language !== "" ? I18n.text(key, params || ({})) : ""
    }
    function present() {
        if (firstOpen) {
            x = Math.round(hostWindow.x + (hostWindow.width - width) / 2)
            y = Math.round(hostWindow.y + (hostWindow.height - height) / 2)
            firstOpen = false
        }
        pythonDraft = api.pythonPath
        show()
        raise()
        requestActivate()
        api.refresh()
    }
    Connections {
        target: win.api
        function onStateChanged() {
            if (!pythonField.activeFocus) win.pythonDraft = win.api.pythonPath
        }
    }
    Shortcut {
        sequence: "Escape"
        enabled: win.visible
        onActivated: win.hide()
    }

    Rectangle {
        id: frame
        anchors.fill: parent
        radius: Shell.theme.radiusLg
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border

        Rectangle {
            id: titleBar
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: 40
            color: "transparent"
            Text {
                anchors.left: parent.left
                anchors.leftMargin: 14
                anchors.verticalCenter: parent.verticalCenter
                text: win.t("video.download.title")
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                font.weight: Font.DemiBold
            }
            MouseArea {
                objectName: "videoDownloadTitleDrag"
                anchors.left: parent.left
                anchors.right: closeButton.left
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                acceptedButtons: Qt.LeftButton
                onPressed: win.startSystemMove()
            }
            FxButton {
                id: closeButton
                objectName: "videoDownloadClose"
                anchors.right: parent.right
                anchors.rightMargin: 10
                anchors.verticalCenter: parent.verticalCenter
                compact: true
                label: win.t("video.download.close")
                onActivated: win.hide()
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Shell.theme.border
            }
        }

        ScrollView {
            anchors.top: titleBar.bottom
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: 12
            clip: true
            contentWidth: availableWidth
            ScrollBar.vertical: VScrollBar {}

            ColumnLayout {
                width: parent.width
                spacing: 8

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    FxTextField {
                        id: urlField
                        objectName: "videoDownloadUrl"
                        Layout.fillWidth: true
                        placeholderText: win.t("video.download.url_placeholder")
                        text: win.urlText
                        onTextEdited: win.urlText = text
                    }
                    PrimaryButton {
                        objectName: "videoDownloadStart"
                        label: win.api.busy ? win.t("video.download.cancel")
                                           : win.t("video.download.start")
                        enabled: win.api.busy || win.urlText.trim() !== ""
                        onActivated: {
                            if (win.api.busy) {
                                win.api.cancel()
                            } else {
                                win.api.start(win.urlText.trim(),
                                              win.qualityCodes[win.qualityIndex],
                                              win.mergeMp4, win.cookieText.trim())
                            }
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        text: win.t("video.download.quality_label")
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                    FxComboBox {
                        objectName: "videoDownloadQuality"
                        Layout.preferredWidth: 132
                        model: [win.t("video.download.quality.480p"),
                                win.t("video.download.quality.720p"),
                                win.t("video.download.quality.1080p"),
                                win.t("video.download.quality.best")]
                        currentIndex: win.qualityIndex
                        label: model[currentIndex]
                        accessibleName: win.t("video.download.quality_label")
                        onActivated: function (index) {
                            currentIndex = index
                            win.qualityIndex = index
                        }
                    }
                    Item { Layout.fillWidth: true }
                    FxSwitch {
                        objectName: "videoDownloadMerge"
                        checked: win.mergeMp4
                        accessibleName: win.t("video.download.merge_label")
                        onToggled: function (on) { win.mergeMp4 = on }
                    }
                    Text {
                        text: win.t("video.download.merge_label")
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    FxTextField {
                        objectName: "videoDownloadCookies"
                        Layout.fillWidth: true
                        placeholderText: win.t("video.download.cookies_placeholder")
                        text: win.cookieText
                        onTextEdited: win.cookieText = text
                    }
                    FxButton {
                        objectName: "videoDownloadCookiesBrowse"
                        compact: true
                        label: win.t("video.download.cookies_browse")
                        onActivated: cookiesDialog.open()
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        text: win.t("video.download.directory_label")
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                    Text {
                        objectName: "videoDownloadDirectory"
                        Layout.fillWidth: true
                        text: win.api.directory
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontMicro
                        elide: Text.ElideMiddle
                    }
                    FxButton {
                        objectName: "videoDownloadChangeDir"
                        compact: true
                        label: win.t("video.download.change_dir")
                        onActivated: dirDialog.open()
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        text: win.t("video.download.environment_label")
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontCaption
                    }
                    FxTextField {
                        id: pythonField
                        objectName: "videoDownloadPython"
                        Layout.fillWidth: true
                        placeholderText: win.t("video.download.python_placeholder")
                        text: win.pythonDraft
                        onTextEdited: win.pythonDraft = text
                        onEditingFinished: win.api.setPython(win.pythonDraft)
                    }
                    FxButton {
                        objectName: "videoDownloadProbe"
                        compact: true
                        label: win.t("video.download.probe")
                        onActivated: {
                            win.api.setPython(win.pythonDraft)
                            win.api.probe()
                        }
                    }
                }

                Text {
                    objectName: "videoDownloadEnvHint"
                    Layout.fillWidth: true
                    visible: !win.api.configured && win.api.probeText === ""
                    text: win.t("video.download.probe_unconfigured")
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.Wrap
                }
                Text {
                    objectName: "videoDownloadProbeResult"
                    Layout.fillWidth: true
                    visible: text !== ""
                    text: win.api.probeText
                    textFormat: Text.PlainText
                    color: win.api.probeOk ? Shell.theme.success : Shell.theme.failure
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.Wrap
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 8
                    radius: 4
                    color: Shell.theme.surfaceAlt
                    Rectangle {
                        height: parent.height
                        radius: 4
                        color: Shell.theme.accent
                        width: parent.width * Math.max(0, Math.min(1, win.api.ratio))
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        objectName: "videoDownloadStage"
                        Layout.fillWidth: true
                        text: win.api.stageText
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        elide: Text.ElideRight
                    }
                    Text {
                        objectName: "videoDownloadPercent"
                        text: win.t("video.download.percent", { percent: Math.round(win.api.ratio * 100) })
                        textFormat: Text.PlainText
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                    }
                }
                Text {
                    objectName: "videoDownloadStats"
                    Layout.fillWidth: true
                    visible: text !== ""
                    text: win.api.statsText
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                }
                Text {
                    objectName: "videoDownloadStatus"
                    Layout.fillWidth: true
                    text: win.api.statusText
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.Wrap
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    visible: win.api.completed
                    spacing: 6
                    Text {
                        objectName: "videoDownloadResultName"
                        Layout.fillWidth: true
                        text: win.t("video.download.result_label", { name: win.api.resultName })
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: Shell.theme.fontCaption
                        font.weight: Font.DemiBold
                        elide: Text.ElideMiddle
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Item { Layout.fillWidth: true }
                        FxButton {
                            objectName: "videoDownloadOpenDir"
                            compact: true
                            label: win.t("video.download.open_folder")
                            enabled: win.api.resultDirectory !== ""
                            onActivated: Shell.openLocalPath(win.api.resultDirectory)
                        }
                        FxButton {
                            objectName: "videoDownloadUseInClip"
                            compact: true
                            label: win.t("video.download.use_in_clip")
                            enabled: win.api.resultPath !== ""
                            onActivated: {
                                if (Shell.showPreviewNotice()) return
                                win.hide()
                                Shell.openTool("clip")
                                win.api.useInClip()
                            }
                        }
                    }
                }
                ScrollView {
                    objectName: "videoDownloadLogRawScroll"
                    visible: win.api.logLines.length > 0
                    Layout.fillWidth: true
                    Layout.preferredHeight: 86
                    contentWidth: availableWidth
                    clip: true
                    ScrollBar.vertical: VScrollBar {}
                    Text {
                        objectName: "videoDownloadLogRaw"
                        width: parent.width
                        text: win.api.logLines.join("\n")
                        textFormat: Text.PlainText
                        wrapMode: Text.WrapAnywhere
                        color: Shell.theme.textSecondary
                        font.pixelSize: Shell.theme.fontMicro
                    }
                }
            }
        }
    }

    Dialogs.FileDialog {
        id: cookiesDialog
        title: win.t("video.download.cookies_dialog_title")
        nameFilters: [win.t("video.download.cookies_filter")]
        onAccepted: win.cookieText = Shell.localPath(selectedFile)
    }
    Dialogs.FolderDialog {
        id: dirDialog
        title: win.t("video.download.directory_label")
        onAccepted: win.api.setDirectory(Shell.localPath(selectedFolder))
    }
}
