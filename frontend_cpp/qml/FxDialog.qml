// 统一模态弹窗外壳
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Popup {
    id: dialog

    modal: true
    dim: true
    focus: true
    closePolicy: Popup.CloseOnEscape
    anchors.centerIn: Overlay.overlay
    padding: Shell.theme.spaceLg

    property string title: ""
    property string description: ""
    // 允许调用方关掉标题行（极少数只有说明的确认）
    property bool titleVisible: true
    // 危险操作：标题行左侧显示危险标记；按钮色调仍由调用方决定（项目无危险主按钮）
    property bool danger: false
    // 内容体行距：默认与旧弹窗一致；列表型弹窗可收紧到 spaceSm
    property int bodySpacing: Shell.theme.spaceMd
    // 背景卡片的 objectName（既有场景按名字找背景矩形时用）
    property string backgroundObjectName: ""
    default property alias body: bodyColumn.data
    property alias actions: actionsRow.data

    implicitWidth: 420
    implicitHeight: contentColumn.implicitHeight + topPadding + bottomPadding
    width: Math.min(implicitWidth, parent ? Math.max(280, parent.width - 32) : implicitWidth)
    height: Math.min(implicitHeight, parent ? Math.max(200, parent.height - 32) : implicitHeight)

    background: Rectangle {
        objectName: dialog.backgroundObjectName
        color: Shell.theme.surface
        radius: Shell.theme.radiusLg
        border.width: 1
        border.color: Shell.theme.border

        CardShadow {
            anchors.fill: parent
            cornerRadius: parent.radius
        }
    }

    contentItem: ColumnLayout {
        id: contentColumn
        spacing: Shell.theme.spaceMd

        // 模态框里的 Esc：closePolicy 已覆盖默认关闭
        Keys.onEscapePressed: dialog.escapePressed()

        RowLayout {
            Layout.fillWidth: true
            visible: dialog.titleVisible && dialog.title !== ""
            spacing: Shell.theme.spaceSm

            Rectangle {
                id: dangerMark
                Layout.alignment: Qt.AlignVCenter
                visible: dialog.danger
                implicitWidth: 26
                implicitHeight: 26
                radius: 13
                color: Shell.theme.failureTint

                // 纯形状的「×」：不引入任何文案字符
                Rectangle {
                    anchors.centerIn: parent
                    width: 11
                    height: 2
                    radius: 1
                    color: Shell.theme.failure
                    rotation: 45
                }
                Rectangle {
                    anchors.centerIn: parent
                    width: 11
                    height: 2
                    radius: 1
                    color: Shell.theme.failure
                    rotation: -45
                }
            }

            Text {
                Layout.fillWidth: true
                Layout.alignment: Qt.AlignVCenter
                text: dialog.title
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
            }
        }

        Text {
            Layout.fillWidth: true
            visible: dialog.description !== ""
            text: dialog.description
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            lineHeight: 1.45
            wrapMode: Text.Wrap
        }

        ColumnLayout {
            id: bodyColumn
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: dialog.bodySpacing
        }

        RowLayout {
            id: footerRow
            Layout.fillWidth: true
            visible: actionsRow.implicitWidth > 0
            spacing: Shell.theme.spaceSm

            Item { Layout.fillWidth: true }
            RowLayout {
                id: actionsRow
                spacing: Shell.theme.spaceSm
            }
        }
    }

    // NoAutoClose 的调用方（例如位置确认弹窗）用 Esc 触发自己的取消逻辑
    signal escapePressed()
}
