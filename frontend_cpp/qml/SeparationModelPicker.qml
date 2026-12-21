// 去背景音乐「分离模型」下拉（Mini-BS-RoFormer 快 / BS-RoFormer Revive 高质量）。
// 纯选择组件：两路径框、校验结果、许可与边界文案由设置页和控制器负责；
// 切换即经 Shell.clip.setSeparationBackend 保存（服务端校验失败走错误码目录）。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

RowLayout {
    id: picker

    function text(key) {
        return I18n.language !== "" ? I18n.text(key) : ""
    }

    // 3c：「更换」从裁剪页跳过来时，把焦点放到这个下拉上。
    function focusCombo() {
        backendCombo.forceActiveFocus()
    }

    readonly property var rows: [
        { value: "mini_onnx", key: "settings.separation.backend_mini",
          license: "settings.separation.license_mini" },
        { value: "bs_roformer", key: "settings.separation.backend_revive",
          license: "settings.separation.license_revive" },
        { value: "mel_band", key: "settings.separation.backend_mel",
          license: "settings.separation.license_mel" }
    ]
    readonly property int current: {
        const backend = Shell.clip.separationBackend
        for (let i = 0; i < rows.length; ++i)
            if (rows[i].value === backend) return i
        return 0
    }

    spacing: Shell.theme.spaceSm

    Text {
        Layout.preferredWidth: 180
        text: picker.text("settings.separation.backend")
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontCaption
    }
    FxComboBox {
        id: backendCombo
        objectName: "separationBackendPicker"
        // 380：三档收起标签自然宽（sepcopy 场景逐项切换测量）——en mini 299.7、
        // ja mel 321.9、zh mel 与 ja 同量级；380-36=344 内容区全部容纳，右侧许可文案
        // fillWidth+wrap 只多换行不裁字。
        Layout.preferredWidth: 380
        model: {
            const labels = []
            for (let i = 0; i < picker.rows.length; ++i)
                labels.push(picker.text(picker.rows[i].key))
            return labels
        }
        currentIndex: picker.current
        label: model[currentIndex]
        accessibleName: picker.text("settings.separation.backend")
        onActivated: function (index) {
            Shell.clip.setSeparationBackend(picker.rows[index].value)
        }
    }
    Text {
        Layout.fillWidth: true
        text: picker.text(picker.rows[picker.current].license)
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        wrapMode: Text.Wrap
    }
}
