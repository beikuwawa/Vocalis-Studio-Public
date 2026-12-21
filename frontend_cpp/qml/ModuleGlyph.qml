// 首页模块卡图标（纯 QML 绘制）：不引位图资产，颜色跟主题令牌走，深浅皮一致。
// kind: folder | sliders | waveform | gear
import QtQuick
import Vocalis 1.0

Item {
    id: glyph
    property string kind: "folder"
    // 描边/填充同色：home 卡片里用 textSecondary，hover 时由卡片本身提亮背景即可。
    property color stroke: Shell.theme.textSecondary

    implicitWidth: 32
    implicitHeight: 32

    // ---- 文件夹（项目制作）----
    Item {
        anchors.fill: parent
        visible: glyph.kind === "folder"
        Rectangle {
            x: 4; y: 5; width: 13; height: 7; radius: 2
            color: glyph.stroke
        }
        Rectangle {
            x: 4; y: 9; width: 24; height: 17; radius: 4
            color: "transparent"
            border.width: 2
            border.color: glyph.stroke
        }
    }

    // ---- 推子（工具调用）----
    Item {
        anchors.fill: parent
        visible: glyph.kind === "sliders"
        Repeater {
            model: 3
            delegate: Item {
                required property int index
                width: 26
                height: 8
                x: 3
                y: 4 + index * 9
                Rectangle {
                    width: 26; height: 2; radius: 1
                    color: glyph.stroke
                    anchors.verticalCenter: parent.verticalCenter
                }
                Rectangle {
                    width: 8; height: 8; radius: 4
                    x: 3 + index * 8
                    anchors.verticalCenter: parent.verticalCenter
                    color: Shell.theme.surface
                    border.width: 2
                    border.color: glyph.stroke
                }
            }
        }
    }

    // ---- 波形（语音配置）----
    Item {
        anchors.fill: parent
        visible: glyph.kind === "waveform"
        Repeater {
            model: [8, 16, 24, 15, 9]
            delegate: Rectangle {
                required property int index
                required property var modelData
                width: 3
                radius: 1.5
                height: modelData
                x: 5 + index * 6
                anchors.verticalCenter: parent.verticalCenter
                color: glyph.stroke
            }
        }
    }

    // ---- 齿轮（设置）----
    Item {
        anchors.fill: parent
        visible: glyph.kind === "gear"
        Repeater {
            model: 8
            delegate: Rectangle {
                required property int index
                width: 3.5
                height: 6
                radius: 1
                x: 14.2
                y: 1
                color: glyph.stroke
                transform: Rotation {
                    origin.x: 1.75
                    origin.y: 15
                    angle: index * 45
                }
            }
        }
        Rectangle {
            anchors.centerIn: parent
            width: 18
            height: 18
            radius: 9
            color: "transparent"
            border.width: 2
            border.color: glyph.stroke
        }
        Rectangle {
            anchors.centerIn: parent
            width: 5
            height: 5
            radius: 2.5
            color: glyph.stroke
        }
    }
}
