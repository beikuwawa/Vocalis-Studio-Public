// 指定标签宽度时按列左对齐并折行，其余沿用右对齐单行。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

RowLayout {
    id: kv
    property string label: ""
    property string value: ""
    // 技术标识（路径 / 版本 / bank 名）用等宽；纯文案可关掉
    property bool monoValue: true
    property real labelWidth: 0
    readonly property bool alignedColumns: labelWidth > 0

    Layout.fillWidth: true
    spacing: 12

    Text {
        text: kv.label
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: kv.alignedColumns ? Shell.theme.fontCaption : Shell.theme.fontMicro
        Layout.alignment: kv.alignedColumns ? Qt.AlignTop : Qt.AlignVCenter
        Layout.preferredWidth: kv.alignedColumns ? kv.labelWidth : implicitWidth
        wrapMode: kv.alignedColumns ? Text.Wrap : Text.NoWrap
    }
    Item { visible: !kv.alignedColumns; Layout.fillWidth: true }
    Text {
        Layout.fillWidth: kv.alignedColumns
        Layout.preferredWidth: kv.alignedColumns ? 1 : implicitWidth
        Layout.maximumWidth: kv.alignedColumns ? Infinity : Math.max(0, kv.width * 0.68)
        text: kv.value
        textFormat: Text.PlainText
        color: Shell.theme.text
        font.pixelSize: kv.alignedColumns ? Shell.theme.fontCaption : Shell.theme.fontMicro
        font.family: kv.monoValue ? "Consolas" : ""
        horizontalAlignment: kv.alignedColumns ? Text.AlignLeft : Text.AlignRight
        wrapMode: kv.alignedColumns ? Text.Wrap : Text.NoWrap
        elide: kv.alignedColumns ? Text.ElideNone : Text.ElideMiddle
        Layout.alignment: kv.alignedColumns ? Qt.AlignTop : Qt.AlignVCenter
        ToolTip.visible: kvHover.hovered && truncated
        ToolTip.text: kv.value
        HoverHandler { id: kvHover }
    }
}
