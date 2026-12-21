// 设置页链接字段（M4 B3）：标签 + 输入框 + 字段错误行。组件入参声明（M3 同
// NavTab.label）不属于被禁的派生状态；编辑回传走 fieldEdited 信号，路径转换/
// 校验全部留在 C++。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

ColumnLayout {
    id: linkField

    property string label
    property string fieldText
    property string errorText
    // 驱动取证用：把名字透传给内部输入框（--ui-drive 要逐字段读写）。
    property string fieldObjectName: ""
    signal fieldEdited(string value)

    Layout.fillWidth: true
    spacing: Shell.theme.spaceXs

    Text {
        text: linkField.label
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
        font.weight: Font.Medium
    }
    FxTextField {
        id: input
        objectName: linkField.fieldObjectName
        Layout.fillWidth: true
        Binding on text {
            value: linkField.fieldText
            restoreMode: Binding.RestoreNone
        }
        onTextEdited: linkField.fieldEdited(input.text)
    }
    Text {
        visible: linkField.errorText !== ""
        text: linkField.errorText
        color: Shell.theme.danger
        font.pixelSize: Shell.theme.fontMicro
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
    }
}
