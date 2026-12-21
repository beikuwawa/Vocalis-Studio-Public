// 外观页字段行（2026-11-04 重做）：label 左 140 + **真下拉** + 可选预览按钮。
//
// 为什么不再用「自绘值框 + 居中模态选择器」：那套要两步（点值框 → 弹窗里再点一行），
// 值框长得像下拉却不是下拉，用户的原话是「做了很多可选择的但根本切换不了」。
// 现在直接挂项目统一控件 FxComboBox——自带触发器/弹层/键盘（Enter/Space/Down 开、
// Up/Down 走、Enter 选、Esc 关）、三档开合动画，而且 mode 跟「下拉动画」字段联动，
// 换档时本页立刻能看出差别。
//
// 绑定纪律（FxComboBox 文件头写死的那条）：组件内**不写** currentIndex，只发
// activated；这里 currentIndex 绑业务属性、onActivated 回写同一个业务属性。
// 因为写的是业务属性而不是 currentIndex，绑定不被打断，NOTIFY 回来照常刷新。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

GridLayout {
    id: fieldRow
    property string fieldTitle
    property int fieldIndex
    // AppearanceOptionModel*：只读它的 `labels`（模型是 label/value 双 role，
    // FxComboBox 的 delegate 只用 modelData，所以走这条字符串投影）。
    property var options
    property int currentValue
    property bool previewable: false
    signal selected(int index)
    signal previewRequested()

    Layout.fillWidth: true
    columns: width < 520 ? 2 : 3
    columnSpacing: Shell.theme.spaceMd
    rowSpacing: Shell.theme.spaceXs

    Text {
        text: fieldRow.fieldTitle
        color: Shell.theme.text
        font.pixelSize: Shell.theme.fontCaption
        font.weight: Font.DemiBold
        Layout.columnSpan: fieldRow.columns === 2 ? 2 : 1
        Layout.preferredWidth: fieldRow.columns === 2 ? -1 : 140
        Layout.fillWidth: fieldRow.columns === 2
        wrapMode: Text.Wrap
    }

    // ：全部候选横向铺开、点哪个选哪个，不再两步（先开下拉再选）
    FxSegmented {
        id: combo
        // objectName 沿用旧名，查找方不变
        objectName: fieldRow.fieldIndex === 0 ? "appearanceValueBoxPageTransition" : ""
        Layout.fillWidth: true
        Layout.preferredHeight: 30
        stretch: true
        labels: fieldRow.options ? fieldRow.options.labels : []
        currentIndex: fieldRow.currentValue
        onActivated: function (index) { fieldRow.selected(index) }
    }

    // 预览只给「有舞台」的字段（帧率没有可视效果→不显示）。用符号而不是文字，
    // 免得多一个按钮文案要在 i18n 两处登记；读屏名走字段标题。
    Item {
        objectName: fieldRow.fieldIndex === 0
                     ? "appearancePreviewPageTransition"
                     : "appearancePreview" + fieldRow.fieldIndex
        Layout.preferredWidth: Shell.theme.controlHeight
        Layout.preferredHeight: Shell.theme.controlHeight
        visible: fieldRow.previewable

        Rectangle {
            anchors.fill: parent
            radius: Shell.theme.radiusMd
            color: previewHover.hovered ? Shell.theme.tint : "transparent"
            border.width: 1
            border.color: previewHover.hovered ? Shell.theme.accent : Shell.theme.border

            Text {
                anchors.centerIn: parent
                text: "▷"
                color: previewHover.hovered ? Shell.theme.accentText
                                            : Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontBody
            }

            HoverHandler { id: previewHover }
            TapHandler { onTapped: fieldRow.previewRequested() }
            Accessible.role: Accessible.Button
            Accessible.name: fieldRow.fieldTitle
        }
    }
}
