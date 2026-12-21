// 统一文本输入（M5.1）：字体/高度/内边距/底色/边框/焦点全部走主题令牌。
//
// 根是 TextField，`Binding on text` / `onTextChanged` / `onTextEdited` 等调用方
// 写法保持不变。不要再用原生 TextField：Basic 样式的默认字号/字体/高度与页面
// 令牌各自为政，是「同页字体不统一」的主因（静态门 qml_typography 会挡住）。
import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

TextField {
    id: field

    implicitHeight: Shell.theme.controlHeight
    leftPadding: Shell.theme.spaceMd
    rightPadding: Shell.theme.spaceMd
    topPadding: 0
    bottomPadding: 0
    verticalAlignment: TextInput.AlignVCenter

    font.pixelSize: Shell.theme.fontBody
    font.weight: Font.Normal
    color: Shell.theme.text
    placeholderTextColor: Shell.theme.textDisabled
    selectionColor: Shell.theme.tint
    selectedTextColor: Shell.theme.text
    selectByMouse: true

    background: Rectangle {
        radius: Shell.theme.radiusMd
        color: Shell.theme.surfaceAlt
        border.width: 1
        border.color: field.activeFocus ? Shell.theme.accent : Shell.theme.border
    }
}
