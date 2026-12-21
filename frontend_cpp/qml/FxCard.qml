// 统一卡片
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: card
    property string title: ""
    // 卡头右侧状态（"已对齐 / 进行中 / 问题 65 项"这类，调用方已渲染好）
    property string meta: ""
    property color metaColor: Shell.theme.textSecondary
    property Component headerAction: null
    // 允许关掉卡头（内嵌卡 / 纯容器用法）
    property bool headerVisible: true
    // 内容撑满卡片
    property bool bodyFill: false
    default property alias content: body.data

    Layout.fillWidth: true
    implicitHeight: column.implicitHeight
    radius: Shell.theme.radiusLg
    color: Shell.theme.surface
    border.width: 1
    border.color: Shell.theme.border

    CardShadow {
        anchors.fill: parent
        cornerRadius: card.radius
    }

    ColumnLayout {
        id: column
        x: 0
        y: 0
        width: parent.width
        // bodyFill：卡片被拉高时让内容列等高，body 才能用 Layout.fillHeight 吃掉余量
        height: card.bodyFill ? parent.height : implicitHeight
        spacing: 0

        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: card.headerVisible ? 40 : 0
            visible: card.headerVisible

            Text {
                x: 14
                anchors.verticalCenter: parent.verticalCenter
                width: Math.max(0, card.width - 28)
                text: card.title
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                font.weight: Font.DemiBold
                elide: Text.ElideRight
            }
            Text {
                anchors.right: headerActionLoader.active ? headerActionLoader.left : parent.right
                anchors.rightMargin: headerActionLoader.active ? 8 : 14
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, Math.max(0, card.width * (headerActionLoader.active ? 0.34 : 0.5)))
                text: card.meta
                textFormat: Text.PlainText
                color: card.metaColor
                font.pixelSize: Shell.theme.fontMicro
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
            }
            Loader {
                id: headerActionLoader
                anchors.right: parent.right
                anchors.rightMargin: 10
                anchors.verticalCenter: parent.verticalCenter
                width: item ? item.implicitWidth : 0
                height: item ? item.implicitHeight : 0
                active: card.headerAction !== null && card.headerAction !== undefined
                sourceComponent: card.headerAction
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Shell.theme.border
            }
        }

        ColumnLayout {
            id: body
            Layout.fillWidth: true
            Layout.fillHeight: card.bodyFill
            Layout.leftMargin: 14
            Layout.rightMargin: 14
            Layout.topMargin: 12
            Layout.bottomMargin: 12
            spacing: 10
        }
    }
}
