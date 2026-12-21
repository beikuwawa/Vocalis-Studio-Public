// 语音配置：页头
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import Vocalis 1.0

Item {
    id: page
    objectName: "voiceToolsPage"

    function text(key) {
        return I18n.language !== "" ? I18n.text(key) : ""
    }

    FileDialog {
        id: importDialog
        title: page.text("tools.clip.import")
        nameFilters: [page.text("tools.clip.video_filter")]
        onAccepted: Shell.clip.importVideo(selectedFile)
    }
    FolderDialog {
        id: libraryRootDialog
        title: page.text("tools.clip.pick_root")
        onAccepted: Shell.clip.chooseRoot(selectedFolder)
    }

    Rectangle { anchors.fill: parent; color: Shell.theme.bg; z: -1 }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: 22
        anchors.rightMargin: 22
        anchors.topMargin: 18
        anchors.bottomMargin: 14
        spacing: 12

        // 页头
        Item {
            Layout.fillWidth: true
            implicitHeight: 46
            RowLayout {
                anchors.fill: parent
                anchors.bottomMargin: 10
                spacing: 10
                // 返回首页
                Item {
                    id: backHomeLink
                    objectName: "voiceToolsBackHome"
                    Layout.preferredWidth: backHomeRow.implicitWidth
                    Layout.preferredHeight: 24
                    Layout.alignment: Qt.AlignVCenter
                    Accessible.role: Accessible.Button
                    Accessible.name: page.text("production.home.title")
                    Row {
                        id: backHomeRow
                        anchors.centerIn: parent
                        spacing: 4
                        Text {
                            text: "←"
                            textFormat: Text.PlainText
                            color: backHomeHover.hovered ? Shell.theme.accentText : Shell.theme.textSecondary
                            font.pixelSize: 12
                            font.weight: Font.DemiBold
                        }
                        Text {
                            text: page.text("nav.home")
                            textFormat: Text.PlainText
                            color: backHomeHover.hovered ? Shell.theme.accentText : Shell.theme.textSecondary
                            font.pixelSize: 12
                            font.weight: Font.DemiBold
                        }
                    }
                    HoverHandler { id: backHomeHover }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: Shell.fx.requestPage(0)
                    }
                }
                Rectangle {
                    Layout.preferredWidth: 1
                    Layout.preferredHeight: 13
                    color: Shell.theme.border
                    Layout.alignment: Qt.AlignVCenter
                }
                Text {
                    text: page.text("home.card.voice_title")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 15
                    font.weight: Font.Bold
                }
                Text {
                    Layout.fillWidth: true
                    text: page.text("home.card.voice_desc")
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 12
                    elide: Text.ElideRight
                }
                FxButton {
                    objectName: "clipImport"
                    tier: "header"
                    label: page.text("tools.clip.import")
                    onActivated: importDialog.open()
                }
                FxButton {
                    tier: "header"
                    label: page.text("tools.clip.pick_root")
                    enabled: !Shell.clip.envOverride
                    onActivated: libraryRootDialog.open()
                }
                FxButton {
                    objectName: "clipReload"
                    tier: "header"
                    label: page.text("tools.reload")
                    onActivated: Shell.clip.reloadLibrary()
                }
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Shell.theme.border
            }
        }

        // 工作区（素材库 / 预览与分段 / 导出）
        Item {
            objectName: "voiceToolsScroll"
            Layout.fillWidth: true
            Layout.fillHeight: true
            ClipToolPanel {
                objectName: "voiceClipPanel"
                anchors.fill: parent
            }
        }
    }
}
