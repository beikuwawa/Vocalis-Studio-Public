// 无边框壳标题栏（M5-shell）：40px + 拖拽 + min/max/close。
//
// 规格：trainflow GUIDE §3.1（TitleBar 40px）+ window.titlebar=40（主题令牌）。
// 拖拽走 QWindow::startSystemMove()（系统级移动，Aero Snap 天然可用）；双击
// 切最大化。
//
// 窗口按钮图标全部用 QML 图元绘制（横线/描边方框/斜线），**不依赖
// Segoe MDL2 Assets 字体字形**——该字体在某些机器上没有可用字形，会渲染成方块。
// 窗口控制区固定「最小化 / 最大化·还原 / 关闭窗口」三钮：关闭钮永远是 ×，
// 不再随 backMode 变成「返回上一页」（返回语义由各业务页页头/状态条承担）。
// 颜色沿用 textSecondary，关闭钮 hover 时白色；按钮尺寸/hover 底色/点击行为/
// objectName 不变。
import QtQuick
import Vocalis 1.0

Rectangle {
    id: bar
    property Window window

    // 窗口控制钮：图标由子图元绘制，kind 决定最小化/最大化/还原/关闭
    component WinButton: Rectangle {
        id: winButton
        // "min" | "max" | "restore" | "close"
        property string iconKind: "min"
        property bool isClose: false
        signal activated()
        readonly property bool hot: winArea.containsMouse
        readonly property color ink: hot && isClose ? "#ffffff" : Shell.theme.textSecondary
        width: 46
        height: bar.height
        color: hot ? (isClose ? Shell.theme.failure : Shell.theme.surfaceAlt) : "transparent"

        // 全部图标在 14x14 的整数网格上按像素绘制：不使用字体、不使用旋转矩形
        Item {
            id: icon
            anchors.centerIn: parent
            width: 14
            height: 14

            // 最小化：一条 10x1 横线，垂直居中偏下 1px
            Rectangle {
                visible: winButton.iconKind === "min"
                x: 2
                y: 7
                width: 10
                height: 1
                color: winButton.ink
                antialiasing: false
            }
            // 最大化：10x10 描边方框（四条 1px 边，整数坐标）
            Item {
                visible: winButton.iconKind === "max"
                Rectangle { x: 2; y: 2; width: 10; height: 1; color: winButton.ink; antialiasing: false }
                Rectangle { x: 2; y: 11; width: 10; height: 1; color: winButton.ink; antialiasing: false }
                Rectangle { x: 2; y: 3; width: 1; height: 8; color: winButton.ink; antialiasing: false }
                Rectangle { x: 11; y: 3; width: 1; height: 8; color: winButton.ink; antialiasing: false }
            }
            // 还原：两个错位 9x9 描边方框（同样四边像素绘制）
            Item {
                visible: winButton.iconKind === "restore"
                // 后框（左下）
                Rectangle { x: 1; y: 3; width: 9; height: 1; color: winButton.ink; antialiasing: false }
                Rectangle { x: 1; y: 11; width: 9; height: 1; color: winButton.ink; antialiasing: false }
                Rectangle { x: 1; y: 4; width: 1; height: 7; color: winButton.ink; antialiasing: false }
                Rectangle { x: 9; y: 4; width: 1; height: 7; color: winButton.ink; antialiasing: false }
                // 前框（右上），压在后框之上
                Rectangle { x: 4; y: 0; width: 9; height: 1; color: winButton.ink; antialiasing: false }
                Rectangle { x: 4; y: 8; width: 9; height: 1; color: winButton.ink; antialiasing: false }
                Rectangle { x: 4; y: 1; width: 1; height: 7; color: winButton.ink; antialiasing: false }
                Rectangle { x: 12; y: 1; width: 1; height: 7; color: winButton.ink; antialiasing: false }
            }
            // 关闭：像素阶梯画两条 1px 斜线，12x12 内对齐整数网格（无旋转、无抗锯齿）
            Item {
                visible: winButton.iconKind === "close"
                Repeater {
                    model: 12
                    delegate: Item {
                        required property int index
                        Rectangle {
                            x: 1 + index
                            y: 1 + index
                            width: 1
                            height: 1
                            color: winButton.ink
                            antialiasing: false
                        }
                        Rectangle {
                            x: 1 + (11 - index)
                            y: 1 + index
                            width: 1
                            height: 1
                            color: winButton.ink
                            antialiasing: false
                        }
                    }
                }
            }
        }

        MouseArea {
            id: winArea
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: winButton.activated()
        }
    }

    implicitWidth: 200
    implicitHeight: Shell.theme.titlebarHeight
    color: Shell.theme.surface

    // ---- 拖拽区（先声明 = 垫底；窗口按钮是后声明兄弟，事件优先）----
    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.ArrowCursor
        onPressed: bar.window.startSystemMove()
        onDoubleClicked: bar.window.visibility =
                         bar.window.visibility === Window.Maximized ? Window.Windowed
                                                                    : Window.Maximized
    }

    Text {
        anchors.verticalCenter: parent.verticalCenter
        x: Shell.theme.spaceLg
        text: "Vocalis Studio"
        color: Shell.theme.text
        font.pixelSize: Shell.theme.fontSubtitle
        font.weight: Font.DemiBold
    }

    // ---- 窗口控制（右对齐）----
    Row {
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom

        WinButton {
            objectName: "titleMinButton"
            iconKind: "min"
            onActivated: bar.window.showMinimized()
        }
        WinButton {
            objectName: "titleMaxButton"
            iconKind: bar.window.visibility === Window.Maximized ? "restore" : "max"
            onActivated: bar.window.visibility =
                         bar.window.visibility === Window.Maximized ? Window.Windowed
                                                                    : Window.Maximized
        }
        WinButton {
            objectName: "titleCloseButton"
            iconKind: "close"
            isClose: true
            Accessible.role: Accessible.Button
            Accessible.name: qsTr("关闭窗口")
            onActivated: bar.window.close()
        }
    }

    // ---- 底部分隔线 ----
    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 1
        color: Shell.theme.border
    }
}
