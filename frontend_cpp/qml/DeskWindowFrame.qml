import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import Vocalis 1.0

// 音频调度台窗口外壳
Item {
    id: frame
    // 用 var 保留 origin 的静态检查口径，避免把 QML Window 的动态属性当成缺失
    property var desk
    required property bool hasBackdrop
    readonly property alias body: workArea
    // 标题栏右侧动作区，由调度台窗口注入
    default property alias titleActions: titleActionsRow.data
    readonly property int titleBarHeight: 42

    opacity: desk.popOpacity

    // 稿子阴影：0 34px 90px -28px rgba(40,34,28,.45)，用两层低透明矩形近似
    Rectangle {
        anchors.fill: parent
        anchors.leftMargin: -10
        anchors.rightMargin: -10
        anchors.topMargin: 6
        anchors.bottomMargin: -18
        radius: frame.desk.outlineRadius + 10
        color: Shell.theme.shadowColor
        opacity: 0.16
    }
    Rectangle {
        anchors.fill: parent
        anchors.leftMargin: -4
        anchors.rightMargin: -4
        anchors.topMargin: 2
        anchors.bottomMargin: -8
        radius: frame.desk.outlineRadius + 4
        color: Shell.theme.shadowColor
        opacity: 0.10
    }

    // 暖白面板
    Rectangle {
        id: panel
        anchors.fill: parent
        radius: frame.desk.outlineRadius
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border
    }

    Item {
        id: titleBar
        anchors { left: parent.left; right: parent.right; top: parent.top; leftMargin: 14; rightMargin: 12; topMargin: 0 }
        height: frame.titleBarHeight

        Text {
            anchors { left: parent.left; verticalCenter: parent.verticalCenter }
            text: frame.desk.title
            textFormat: Text.PlainText
            color: Shell.theme.text
            font.pixelSize: 13
            font.weight: Font.DemiBold
        }
        MouseArea {
            objectName: "audioDeskTitleDrag"
            anchors { left: parent.left; right: titleActionsRow.left; top: parent.top; bottom: parent.bottom; rightMargin: 6 }
            acceptedButtons: Qt.LeftButton
            onPressed: frame.desk.startSystemMove()
        }
        RowLayout {
            id: titleActionsRow
            anchors { right: closeButton.left; rightMargin: 8; verticalCenter: parent.verticalCenter }
            spacing: 7
        }
        DeskGlassButton {
            id: closeButton
            objectName: "audioDeskClose"
            anchors { right: parent.right; verticalCenter: parent.verticalCenter }
            label: qsTr("关闭音频调度台")
            compact: true
            dismissGlyph: true
            onActivated: frame.desk.dismiss()
        }
        Rectangle {
            anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
            height: 1
            color: Shell.theme.border
        }
    }
    Item {
        id: workArea
        anchors { top: titleBar.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
    }
    Repeater {
        model: [Qt.LeftEdge, Qt.RightEdge, Qt.TopEdge, Qt.BottomEdge, Qt.TopEdge | Qt.LeftEdge,
                Qt.TopEdge | Qt.RightEdge, Qt.BottomEdge | Qt.LeftEdge, Qt.BottomEdge | Qt.RightEdge]
        MouseArea {
            required property int modelData
            readonly property bool horizontalEdge: (modelData & (Qt.LeftEdge | Qt.RightEdge)) !== 0
            readonly property bool verticalEdge: (modelData & (Qt.TopEdge | Qt.BottomEdge)) !== 0
            width: horizontalEdge ? (verticalEdge ? 10 : 4) : frame.width - 20
            height: verticalEdge ? (horizontalEdge ? 10 : 4) : frame.height - 20
            x: (modelData & Qt.RightEdge) ? frame.width - width : (horizontalEdge ? 0 : 10)
            y: (modelData & Qt.BottomEdge) ? frame.height - height : (verticalEdge ? 0 : 10)
            cursorShape: !verticalEdge ? Qt.SizeHorCursor : !horizontalEdge ? Qt.SizeVerCursor :
                (modelData === (Qt.TopEdge | Qt.LeftEdge) || modelData === (Qt.BottomEdge | Qt.RightEdge))
                ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor
            onPressed: frame.desk.startSystemResize(modelData)
        }
    }
}
