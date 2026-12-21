// 0px 卡片（GUIDE §7.1）：白面 + 分层阴影，无边框；标题/副标题/状态行统一。
// default content 进 body ColumnLayout；需要的额外布局由调用方设置 Layout.*。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: card
    property string title
    property string subtitle
    property string statusText
    property color statusColor: Shell.theme.textSecondary
    property string stageText
    // 实心面：不采样背景层，画 surface 色。给「会被滚动到的表单卡」用——
    // LiquidGlass 的抓取框是 mapToItem 算出来的绝对矩形，而 mapToItem 不是可通知
    // 依赖，页面滚动后不会重算（见 docs/frontend_qml.md §3）；滚动距离一大，
    // 采样框越出背景层就画成一条黑。
    property bool solidFace: false
    // 页面滚动时重算玻璃抓取框（宿主绑 ScrollView 滚动条 position）；见 LiquidGlass。
    property real glassRecompute: 0.0
    default property alias content: body.data
    // 挂在透视板上：玻璃/阴影/兜底面由 PerspectiveSlab 统一画，本卡只留内容。
    property bool slabHosted: false

    Layout.fillWidth: true
    implicitHeight: contentColumn.implicitHeight + 2 * Shell.theme.spaceLg
    radius: Shell.theme.radiusLg
    color: "transparent"
    border.width: 0
    // 深色主题：玻璃用白色薄雾提亮（否则采样深底 → 整卡发黑）。
    readonly property bool glassDark: Shell.theme.bg.hslLightness < 0.5

    // 不透明兜底：独立页/无背景层时（测试、预览）仍是一张实心卡；
    // solidFace 的表单卡也走这一条。
    Rectangle {
        anchors.fill: parent
        radius: card.radius
        color: Shell.theme.surface
        visible: (!GlassBackdrop.layer || card.solidFace) && !card.slabHosted
    }

    // 液态玻璃：采样 Root 的装饰背景层（FBO 每卡一个，只给真卡片用）。
    LiquidGlass {
        anchors.fill: parent
        visible: !!GlassBackdrop.layer && !card.slabHosted && !card.solidFace
        sourceItem: GlassBackdrop.layer
        cornerRadius: card.radius
        refraction: 0.10
        bevelDepth: 0.11
        bevelWidth: 0.03
        frost: card.glassDark ? 0.16 : 0.18
        dispersion: 0.14
        tiltX: 0
        tiltY: 0
        tintColor: card.glassDark ? "#FFFFFF" : Shell.theme.surface
        tintStrength: card.glassDark ? 0.22 : 0.06
        specularIntensity: card.glassDark ? 1.2 : 1.5
        recomputeTick: card.glassRecompute
        // 卡片被收起（visible: false）时别继续漂高光：QML 的无限动画不看祖先可见性。
        animated: card.visible
    }

    // 边缘与焦点环画在玻璃之上（子项在父项绘制之后）。
    Rectangle {
        anchors.fill: parent
        radius: card.radius
        color: "transparent"
        border.width: card.border.width
        border.color: card.border.color
        visible: !card.slabHosted
    }

    CardShadow {
        anchors.fill: parent
        cornerRadius: card.radius
        // 玻璃层之上的话阴影会盖住卡片内容：压到最底。普通玻璃态不要阴影
        //（半透明面板叠投影会在左缘留一道暗边）；透视板另有梯形投影，这里不重复画。
        visible: !card.slabHosted && !GlassBackdrop.layer
        z: -1
    }

    // 顶部柔光：给玻璃一个上亮下暗的「厚度」读感（无背景层时也可用）。
    Rectangle {
        anchors.fill: parent
        radius: card.radius
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop {
                position: 0.0
                color: card.glassDark ? "#26FFFFFF" : "#5CFFFFFF"
            }
            GradientStop { position: 0.45; color: "#00FFFFFF" }
            GradientStop { position: 1.0; color: "#00FFFFFF" }
        }
        visible: !!GlassBackdrop.layer && !card.slabHosted
    }

    ColumnLayout {
        id: contentColumn
        anchors.fill: parent
        anchors.margins: Shell.theme.spaceLg
        spacing: Shell.theme.spaceMd

        RowLayout {
            Layout.fillWidth: true
            spacing: Shell.theme.spaceSm

            StageBadge {
                visible: card.stageText !== ""
                text: card.stageText
                diameter: 26
            }

            ColumnLayout {
                spacing: 2
                Layout.fillWidth: true
                Text {
                    visible: card.title !== ""
                    text: card.title
                    color: Shell.theme.text
                    font.pixelSize: Shell.theme.fontSubtitle
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
                Text {
                    visible: card.subtitle !== ""
                    text: card.subtitle
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontCaption
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
            }

            RowLayout {
                visible: card.statusText !== ""
                spacing: 6
                Rectangle {
                    Layout.preferredWidth: 7
                    Layout.preferredHeight: 7
                    radius: 3.5
                    color: card.statusColor
                }
                Text {
                    text: card.statusText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                }
            }
        }

        ColumnLayout {
            id: body
            Layout.fillWidth: true
            // 卡片被 Layout.fillHeight 拉高时，剩余空间必须由 body 吸收：
            // 否则列布局把余量摊到各子项之间，标题下方出现一段悬空空白。
            Layout.fillHeight: true
            Layout.alignment: Qt.AlignTop
            spacing: Shell.theme.spaceSm
        }
    }
}
