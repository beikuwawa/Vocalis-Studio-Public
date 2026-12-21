// 装饰背景层：液态玻璃的「折射素材」。
// 白底产品 UI 上纯色背景折射不可见，这里放低饱和的品牌色光晕 + 细网格，
// 让玻璃边缘的折射/色散/焦散有内容可扭。整体透明度克制，不抢正文。
//
// 被 GlassBackdrop.layer 引用；卡片用 LiquidGlass 采样它（不采样本层之上的内容）。
import QtQuick
import Vocalis 1.0

Item {
    id: backdropLayer
    readonly property bool dark: Shell.theme.bg.hslLightness < 0.5

    // 底色渐变：上浅下深，给玻璃一个可读的明暗方向。
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop {
                position: 0.0
                color: backdropLayer.dark ? Qt.lighter(Shell.theme.bg, 1.22) : Shell.theme.surface
            }
            GradientStop {
                position: 1.0
                color: backdropLayer.dark ? Qt.darker(Shell.theme.bg, 1.15) : Shell.theme.bg
            }
        }
    }

    // 全页强调色薄雾：让玻璃在页面中央也采得到主题色（光晕只贴边时中央是死白）。
    Rectangle {
        anchors.fill: parent
        color: Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                       Shell.theme.accent.b, backdropLayer.dark ? 0.10 : 0.07)
    }

    // 内容区后方一团次级强调：最近项目/组件卡后面不是死白。
    Glow {
        x: -backdropLayer.width * 0.10
        y: backdropLayer.height * 0.28
        width: backdropLayer.width * 0.75
        height: width
        innerColor: Qt.rgba(Shell.theme.accentHover.r, Shell.theme.accentHover.g,
                            Shell.theme.accentHover.b,
                            backdropLayer.dark ? 0.16 : 0.11)
        outerColor: Qt.rgba(Shell.theme.accentHover.r, Shell.theme.accentHover.g,
                            Shell.theme.accentHover.b, 0)
        center: Qt.vector2d(0.5, 0.5)
        radius: width * 0.5
        power: 2.0
    }

    // 三团光晕：主色跟随主题强调色（改紫即紫），青/强调色浅档做层次。
    Glow {
        x: backdropLayer.width * 0.70
        y: -backdropLayer.height * 0.45
        width: backdropLayer.width * 0.66
        height: width
        innerColor: Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                            Shell.theme.accent.b,
                            backdropLayer.dark ? 0.48 : 0.42)
        outerColor: Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                            Shell.theme.accent.b, 0)
        center: Qt.vector2d(0.5, 0.5)
        radius: width * 0.5
        power: 1.9
    }
    Glow {
        x: -backdropLayer.width * 0.28
        y: backdropLayer.height * 0.50
        width: backdropLayer.width * 0.58
        height: width
        innerColor: backdropLayer.dark ? Qt.rgba(0.18, 0.71, 0.65, 0.20)
                               : Qt.rgba(0.18, 0.71, 0.65, 0.15)
        outerColor: Qt.rgba(0.18, 0.71, 0.65, 0)
        center: Qt.vector2d(0.5, 0.5)
        radius: width * 0.5
        power: 2.1
    }
    Glow {
        x: backdropLayer.width * 0.34
        y: backdropLayer.height * 0.78
        width: backdropLayer.width * 0.45
        height: width
        innerColor: Qt.rgba(Shell.theme.accentHover.r, Shell.theme.accentHover.g,
                            Shell.theme.accentHover.b,
                            backdropLayer.dark ? 0.22 : 0.15)
        outerColor: Qt.rgba(Shell.theme.accentHover.r, Shell.theme.accentHover.g,
                            Shell.theme.accentHover.b, 0)
        center: Qt.vector2d(0.5, 0.5)
        radius: width * 0.5
        power: 2.2
    }

    // 细网格：给折射提供可分辨的直线（不透明度压到几乎只在玻璃里可见）。
    Item {
        anchors.fill: parent
        opacity: backdropLayer.dark ? 0.55 : 1.0
        Repeater {
            model: Math.ceil(backdropLayer.width / 48)
            Rectangle {
                required property int index
                x: index * 48
                y: 0
                width: 1
                height: backdropLayer.height
                color: backdropLayer.dark ? "#1AFFFFFF" : "#1E2A1E12"
            }
        }
        Repeater {
            model: Math.ceil(backdropLayer.height / 48)
            Rectangle {
                required property int index
                x: 0
                y: index * 48
                width: backdropLayer.width
                height: 1
                color: backdropLayer.dark ? "#1AFFFFFF" : "#1E2A1E12"
            }
        }
    }

    // 顶部柔光：玻璃上缘的 specular 有统一光源感。
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop { position: 0.0; color: "#66FFFFFF" }
            GradientStop { position: 0.35; color: "#00FFFFFF" }
            GradientStop { position: 1.0; color: "#00FFFFFF" }
        }
        opacity: backdropLayer.dark ? 0.18 : 0.5
    }
}
