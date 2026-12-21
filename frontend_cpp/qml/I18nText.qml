// 三语文本（M5.3）：按目录键出字的 Text 派生件。
//
// 为什么不是直调 `I18n.text(key)`：invokable 调用本身不注册语言依赖，切语言后
// 绑定不会重算（tests/test_i18n_catalog.cpp 实证）。这里显式读 `I18n.language`
// （NOTIFY 属性）把依赖注册进绑定，切语言即重算——不重建组件、不 retranslate。
// 带插值的文案一律在 C++ 组好再出属性（QML 零字符串拼接）。
import QtQuick
import Vocalis 1.0

Text {
    id: label
    property string catalogKey: ""

    text: I18n.language !== "" ? I18n.text(label.catalogKey) : ""
    color: Shell.theme.text
    font.pixelSize: Shell.theme.fontBody
    elide: Text.ElideRight
}
