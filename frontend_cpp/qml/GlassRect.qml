// 玻璃矩形（2026-11-04）：给「不是 PanelCard 的自定义卡片」补一层液态玻璃。
//
// 由来：工具台的左栏列表卡和右侧四张卡都是裸 Rectangle + CardShadow + 不透明
// surface，而本页唯一有玻璃的是「经典工具」那张 PanelCard——同一页两种材质。
// 把「兜底底色 + LiquidGlass + 阴影」封成一层，外层 Rectangle 只要把 color
// 设成 transparent 就能复用，布局一行不用改。
//
// 阴影只在没有背景层时画：半透明玻璃叠投影会在左缘留一道暗边
//（PanelCard 那条注释踩过，这里保持同一口径）。
import QtQuick
import Vocalis 1.0

Item {
    id: glass

    property real radius: Shell.theme.radiusLg
    property bool withShadow: true
    property real refraction: 0.10
    property real bevelDepth: 0.11
    property real bevelWidth: 0.03
    property real frost: 0.18
    property real dispersion: 0.14

    readonly property bool glassDark: Shell.theme.bg.hslLightness < 0.5

    // 兜底：独立页/测试没有背景层时仍是一张实心卡。
    Rectangle {
        anchors.fill: parent
        radius: glass.radius
        color: Shell.theme.surface
        visible: !GlassBackdrop.layer
    }

    LiquidGlass {
        anchors.fill: parent
        visible: !!GlassBackdrop.layer
        sourceItem: GlassBackdrop.layer
        cornerRadius: glass.radius
        refraction: glass.refraction
        bevelDepth: glass.bevelDepth
        bevelWidth: glass.bevelWidth
        frost: glass.glassDark ? 0.16 : glass.frost
        dispersion: glass.dispersion
        tintColor: glass.glassDark ? "#FFFFFF" : Shell.theme.surface
        tintStrength: glass.glassDark ? 0.22 : 0.06
        specularIntensity: glass.glassDark ? 1.2 : 1.5
        animated: glass.visible
    }

    // 顶部柔光：与 PanelCard 同一口径，给玻璃一个上亮下暗的厚度读感。
    Rectangle {
        anchors.fill: parent
        radius: glass.radius
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop {
                position: 0.0
                color: glass.glassDark ? "#26FFFFFF" : "#5CFFFFFF"
            }
            GradientStop { position: 0.45; color: "#00FFFFFF" }
            GradientStop { position: 1.0; color: "#00FFFFFF" }
        }
        visible: !!GlassBackdrop.layer
    }

    CardShadow {
        anchors.fill: parent
        cornerRadius: glass.radius
        visible: glass.withShadow && !GlassBackdrop.layer
        z: -1
    }
}
