// 阶段圆徽章（GUIDE §6 的 QML 近似）：淡桃哑光底、细边、顶部轻微高光、
// 很淡的外阴影 + 径向高光与确定性噪点（§2 差异 3 补齐）。
// 光晕/颗粒是固定种子预生成的贴图（tools/gen_noise_textures.py，圆外透明），
// Image 缩放到徽章直径即可：零运行时绘制、零 JS，active/inactive 共用。
import QtQuick
import Vocalis 1.0

Rectangle {
    id: badge
    property string text
    property bool active: false
    property int diameter: 30

    width: diameter
    height: diameter
    radius: diameter / 2
    color: active ? Shell.theme.stageSelected : Shell.theme.stageChip
    border.width: 1
    border.color: active ? Shell.theme.stageSelected : Shell.theme.borderStrong

    // 顶部高光（整圆内缩，避免出现硬切线）
    Rectangle {
        anchors.fill: parent
        anchors.margins: 2
        radius: (badge.diameter - 4) / 2
        color: "#ffffff"
        opacity: 0.22
        Rectangle {
            anchors.fill: parent
            anchors.topMargin: parent.height * 0.56
            radius: parent.radius
            color: badge.color
            opacity: 1.0
        }
    }

    // 径向高光 + 噪点：一张预生成贴图（圆外透明，不需要再裁圆）。
    // 盖在底色之上、文字之下；active/inactive 都走同一条路径。
    Image {
        anchors.fill: parent
        source: "qrc:/textures/badge-glow.png"
        fillMode: Image.PreserveAspectFit
        smooth: true
    }

    Text {
        anchors.centerIn: parent
        text: badge.text
        color: badge.active ? Shell.theme.onAccent : Shell.theme.text
        font.pixelSize: Shell.theme.fontCaption
        font.weight: Font.Bold
    }

    // 很淡的外阴影
    Rectangle {
        z: -1
        anchors.fill: parent
        anchors.margins: -2
        radius: width / 2
        color: Shell.theme.shadowColor
        opacity: 0.12
    }
}
