// 首页模块卡（对齐旧 Widgets 首页四卡）：图标 + 标题 + 一句描述 + 右箭头。
// 禁用态（如「语音配置 · 后续开放」）整卡降透明、无 hover、不可点。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: card
    property string glyphKind: "folder"
    property string title
    property string description
    property bool cardEnabled: true
    // 挂在透视板上：玻璃、阴影、兜底面都由 PerspectiveSlab 在投影后的最终位置统一画，
    // 本卡只留内容（透明底）。再画一遍就是双层玻璃，折射会互相盖掉。
    property bool slabHosted: false
    // 页面滚动时重算玻璃抓取框（宿主绑 ScrollView 滚动条 position）；见 LiquidGlass。
    property real glassRecompute: 0.0
    signal activated()

    implicitHeight: 86
    radius: Shell.theme.radiusLg
    color: "transparent"
    border.width: 0
    opacity: card.cardEnabled ? 1 : 0.55
    readonly property bool glassDark: Shell.theme.bg.hslLightness < 0.5

    Accessible.role: Accessible.Button
    Accessible.name: card.title
    Accessible.description: card.description

    HoverHandler {
        id: hover
        enabled: card.cardEnabled
    }

    // 兜底底色（无背景层时）+ 液态玻璃 + 悬停覆盖层，三层顺序即叠放顺序。
    Rectangle {
        anchors.fill: parent
        radius: card.radius
        color: Shell.theme.surface
        visible: !GlassBackdrop.layer && !card.slabHosted
    }

    LiquidGlass {
        anchors.fill: parent
        visible: !!GlassBackdrop.layer && !card.slabHosted
        sourceItem: GlassBackdrop.layer
        cornerRadius: card.radius
        refraction: 0.11
        bevelDepth: 0.12
        bevelWidth: 0.032
        frost: card.glassDark ? 0.16 : 0.18
        dispersion: 0.15
        animated: card.visible
        tintColor: card.glassDark ? "#FFFFFF" : Shell.theme.surface
        tintStrength: card.glassDark ? 0.20 : 0.05
        specularIntensity: card.glassDark ? 1.2 : 1.55
        recomputeTick: card.glassRecompute
        // 悬停时轻微折射增强，玻璃「活」一点；不做位移，避免布局抖动。
        magnify: hover.hovered && card.cardEnabled ? 1.015 : 1.0
        Behavior on magnify { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
    }

    Rectangle {
        anchors.fill: parent
        radius: card.radius
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop {
                position: 0.0
                color: card.glassDark ? "#2EFFFFFF" : "#66FFFFFF"
            }
            GradientStop { position: 0.5; color: "#00FFFFFF" }
            GradientStop { position: 1.0; color: "#00FFFFFF" }
        }
        visible: !!GlassBackdrop.layer && !card.slabHosted
    }

    Rectangle {
        anchors.fill: parent
        radius: card.radius
        color: hover.hovered && card.cardEnabled ? Shell.theme.tint : "transparent"
        opacity: hover.hovered && card.cardEnabled ? 0.45 : 0
        border.width: 1
        border.color: hover.hovered && card.cardEnabled ? Shell.theme.accent : Shell.theme.border
        Behavior on opacity { NumberAnimation { duration: 160 } }
        Behavior on border.color { ColorAnimation { duration: 160 } }
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 20
        anchors.rightMargin: 18
        spacing: Shell.theme.spaceMd

        ModuleGlyph {
            // 40px 的视觉容器给图标留呼吸，绘制仍按 32 网格。
            Layout.preferredWidth: 40
            Layout.preferredHeight: 40
            Layout.alignment: Qt.AlignVCenter
            kind: card.glyphKind
        }

        ColumnLayout {
            Layout.fillWidth: true
            spacing: 4

            Text {
                text: card.title
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.DemiBold
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Text {
                text: card.description
                color: Shell.theme.textSecondary
                font.pixelSize: Shell.theme.fontCaption
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
        }

        Text {
            text: "›"
            color: hover.hovered && card.cardEnabled
                   ? Shell.theme.accent : Shell.theme.textDisabled
            font.pixelSize: Shell.theme.fontTitle
            font.weight: Font.DemiBold
            Layout.alignment: Qt.AlignVCenter
        }
    }

    MouseArea {
        anchors.fill: parent
        enabled: card.cardEnabled
        cursorShape: Qt.PointingHandCursor
        onClicked: card.activated()
    }
}
