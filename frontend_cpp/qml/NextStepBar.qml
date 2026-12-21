// 下一步条（参考 §4.1/§4.2）：阶段徽章 + 「下一步 · X」+ 进入按钮。
// 只做导航，不承载业务动作（每页唯一主操作仍在页头）。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: bar
    property string stageText: ""
    property string titleKey: ""
    property int targetPage: 0
    signal activated()

    Layout.fillWidth: true
    implicitHeight: 52
    radius: Shell.theme.radiusMd
    color: Shell.theme.surfaceAlt
    border.width: 0

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: Shell.theme.spaceMd
        anchors.rightMargin: Shell.theme.spaceMd
        spacing: Shell.theme.spaceSm

        StageBadge {
            text: bar.stageText
            diameter: 24
        }

        ColumnLayout {
            spacing: 1
            Layout.fillWidth: true
            I18nText {
                catalogKey: "flow.next.label"
                font.pixelSize: Shell.theme.fontMicro
                color: Shell.theme.textSecondary
            }
            I18nText {
                catalogKey: bar.titleKey
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.DemiBold
                Layout.fillWidth: true
            }
        }

        FxButton {
            objectName: "flowNextButton"
            label: I18n.language !== "" ? I18n.text("flow.next.enter") : ""
            onActivated: bar.activated()
        }
    }

    TapHandler {
        acceptedButtons: Qt.LeftButton
        onTapped: bar.activated()
    }
}
