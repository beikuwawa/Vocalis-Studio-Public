// 流水线阶段卡（参考 GUIDE §3.3）：编号徽章 + 标题 + 状态点 + 主值 + 说明 + 「查看」。
//
// 状态：0=done（绿点「已完成」）1=active（暖点 + 进行中）2=pending（灰点「待开始」）。
// 失败态预览只改当前页那张卡（failure 色 + 「失败」），其它页保持原状态。
// 选中卡：2px 浅暖描边（预览态换 failure_border）；未选中 1px border。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: card
    property string stageText: ""
    property string titleKey: ""
    property string valueText: ""
    property string metaText: ""
    property int state: 2
    property bool selected: false
    property bool failed: false
    property string footerText: ""
    signal activated()

    Layout.fillWidth: true
    Layout.maximumWidth: 340
    implicitHeight: content.implicitHeight + 2 * Shell.theme.spaceLg
    radius: Shell.theme.radiusLg
    color: "transparent"
    border.width: 0
    readonly property bool glassDark: Shell.theme.bg.hslLightness < 0.5

    // 页内签切换：图2 顶部 01/02/03/04 四张阶段卡，切到哪张哪张按
    // Shell.appearance.innerSwap 的六式入场（slide/push/fade/flip/wipe/stack）。
    // 此前这个设置只驱动预览窗和设置页分区，接错了位置（2026-11-04 澄清）。
    transform: Translate { id: cardOffset }
    ParallelAnimation {
        running: card.selected
        PropertyAnimation {
            target: card; property: "opacity"; from: 0; to: 1; duration: 420
            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
        }
        PropertyAnimation {
            target: cardOffset; property: "x"
            from: (Shell.appearance.innerSwap === 0 || Shell.appearance.innerSwap === 4)
                  ? card.width : 0
            to: 0; duration: 420
            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
        }
        PropertyAnimation {
            target: cardOffset; property: "y"
            from: Shell.appearance.innerSwap === 1 ? card.height
                  : (Shell.appearance.innerSwap === 5 ? 12 : 0)
            to: 0; duration: 420
            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
        }
        PropertyAnimation {
            target: card; property: "scale"
            from: Shell.appearance.innerSwap === 2 ? 1.015
                  : (Shell.appearance.innerSwap === 5 ? 0.985 : 1)
            to: 1; duration: 420
            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
        }
    }

    // 兜底底色 + 液态玻璃 + 描边层（描边要在玻璃之上）。
    Rectangle {
        anchors.fill: parent
        radius: card.radius
        color: Shell.theme.surface
        visible: !GlassBackdrop.layer
    }
    LiquidGlass {
        anchors.fill: parent
        visible: !!GlassBackdrop.layer
        sourceItem: GlassBackdrop.layer
        cornerRadius: card.radius
        refraction: 0.10
        bevelDepth: 0.11
        bevelWidth: 0.03
        frost: card.glassDark ? 0.16 : 0.18
        dispersion: 0.13
        animated: false
        tintColor: card.glassDark ? "#FFFFFF" : Shell.theme.surface
        tintStrength: card.glassDark ? 0.20 : 0.06
        specularIntensity: card.glassDark ? 1.1 : 1.45
    }
    Rectangle {
        anchors.fill: parent
        radius: card.radius
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop {
                position: 0.0
                color: card.glassDark ? "#26FFFFFF" : "#5CFFFFFF"
            }
            GradientStop { position: 0.5; color: "#00FFFFFF" }
            GradientStop { position: 1.0; color: "#00FFFFFF" }
        }
        visible: !!GlassBackdrop.layer
    }
    Rectangle {
        anchors.fill: parent
        radius: card.radius
        color: "transparent"
        border.width: card.selected ? 2 : 0
        border.color: card.selected
                      ? (card.failed ? Shell.theme.failureBorder : Shell.theme.stageSelected)
                      : "transparent"
    }

    // 键盘可达：Tab 进焦点圈，Enter/Space 与点击同路（触发 activated）。
    activeFocusOnTab: true

    // 焦点环：选中描边之上的 2px focusRing 内圈，键盘可见、点击后仍保留。
    Rectangle {
        anchors.fill: parent
        radius: card.radius
        color: "transparent"
        border.width: 2
        border.color: Shell.theme.focusRing
        visible: card.activeFocus
        z: 2
    }

    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                || event.key === Qt.Key_Space) {
            card.activated()
            event.accepted = true
        }
    }

    Accessible.role: Accessible.Button
    Accessible.name: card.titleKey !== "" && I18n.language !== ""
                     ? I18n.text(card.titleKey) : ""
    Accessible.focusable: true

    CardShadow {
        anchors.fill: parent
        cornerRadius: card.radius
    }

    ColumnLayout {
        id: content
        anchors.fill: parent
        anchors.margins: Shell.theme.spaceLg
        spacing: Shell.theme.spaceSm

        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm

            StageBadge {
                text: card.stageText
                diameter: 28
                active: card.state === 1 || card.selected
            }

            ColumnLayout {
                spacing: 1
                Layout.fillWidth: true
                I18nText {
                    catalogKey: card.titleKey
                    font.pixelSize: Shell.theme.fontBody
                    font.weight: Font.DemiBold
                    Layout.fillWidth: true
                }
                RowLayout {
                    spacing: Shell.theme.spaceXs
                    Rectangle {
                        Layout.preferredWidth: 7
                        Layout.preferredHeight: 7
                        radius: 3.5
                        color: card.failed
                               ? Shell.theme.failure
                               : card.state === 0 ? Shell.theme.success
                                                  : card.state === 1 ? Shell.theme.stageSelected
                                                                     : Shell.theme.textDisabled
                    }
                    I18nText {
                        catalogKey: card.failed
                                    ? "flow.state.failed"
                                    : card.state === 0 ? "flow.state.done"
                                                       : card.state === 1 ? "flow.state.active"
                                                                          : "flow.state.pending"
                        font.pixelSize: Shell.theme.fontMicro
                        color: card.failed
                               ? Shell.theme.failure
                               : card.state === 0 ? Shell.theme.success : Shell.theme.textSecondary
                        font.weight: Font.DemiBold
                    }
                    Item { Layout.fillWidth: true }
                }
            }
        }

        Text {
            text: card.valueText
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontTitle
            font.weight: Font.DemiBold
            elide: Text.ElideRight
            Layout.fillWidth: true
        }

        Text {
            text: card.metaText
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            wrapMode: Text.WordWrap
            elide: Text.ElideRight
            maximumLineCount: 2
            Layout.fillWidth: true
        }

        Item { Layout.fillHeight: true }

        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm
            Text {
                visible: card.footerText !== ""
                text: card.footerText
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontMicro
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Item { Layout.fillWidth: true }
            I18nText {
                catalogKey: "flow.stage.open"
                font.pixelSize: Shell.theme.fontCaption
                color: Shell.theme.accentText
                font.weight: Font.Medium
            }
        }
    }

    TapHandler {
        acceptedButtons: Qt.LeftButton
        onTapped: {
            card.forceActiveFocus()
            card.activated()
        }
    }
}
