// 页面切换过场层（M4.1-C）：10 种分块过场的声明式 QML 实现。
//
// 规格：settings_preview.html / components_keep.html 的 CSS/JS 参数逐值照搬
// （层数/时长/错峰 = PageFxController kFxTable；曲线 = cubic-bezier(.22,1,.36,1)）。
// 状态机：fxLayer.srcPhase（0=Idle 1=Cover 2=Reveal）门控每块动画的 running；
// 盖满/揭开完成由 fxLayer 级时钟（PauseAnimation+ScriptAction）回调 C++。
// 块初始位置 = cover 动画起点（屏外），动画覆盖绑定后 Loader 在 Idle 销毁。
// 零 JS：全部为常量三元 + 算术绑定 + 单 invokable 调用。
import QtQuick
import Vocalis 1.0

Item {
    id: fxLayer
    anchors.fill: parent
    // ---- 驱动源属性（默认绑 Shell.fx；预览舞台实例可整体重绑本地状态机）----
    property int srcKind: Shell.fx.kind
    property int srcPhase: Shell.fx.phase
    property int srcLayers: Shell.fx.layers
    property int srcBaseMs: Shell.fx.baseMs
    property int srcStaggerMs: Shell.fx.staggerMs
    property int srcCoverMs: Shell.fx.coverMs
    property bool srcFadeMode: Shell.fx.fadeMode
    // fade（kind 0）不走 FX 层：页面容器透明度由 Root 的页面容器透明度驱动。
    visible: !fxLayer.srcFadeMode && fxLayer.srcPhase !== 0

    // ---- 时钟：盖满 → coverDone（C++ 切页 + 转 Reveal）----
    SequentialAnimation {
        running: fxLayer.srcPhase === 1
        PauseAnimation { duration: fxLayer.srcCoverMs }
        ScriptAction { script: Shell.fx.coverDone() }
    }
    // ---- 时钟：揭开完成 → revealDone（Idle + 冲排队目标）----
    // 时钟不挂 visible：fade 模式下本层不可见，旧写法令 phase 永远停在 Reveal
    //（页面恒透明、后续页签只排队不切换）。可见性只决定画不画，不决定时钟。
    SequentialAnimation {
        running: fxLayer.srcPhase === 2
        PauseAnimation { duration: fxLayer.srcCoverMs + 90 }
        ScriptAction { script: Shell.fx.revealDone() }
    }

    // 过场统一缓动（规格 cubic-bezier(.22,1,.36,1)）：各块 BezierSpline 常量复写。


    // ============================================================
    // 1 竖帘 curtain：6 层 340ms + 32ms；竖条从下滑入，往上退出。
    // ============================================================
    Component {
        id: curtainFx
        Item {
            anchors.fill: parent
            Repeater {
                model: fxLayer.srcLayers
                Rectangle {
                    id: block
                    required property int index
                    x: index * fxLayer.width / fxLayer.srcLayers
                    y: fxLayer.height
                    width: fxLayer.width / fxLayer.srcLayers
                    height: fxLayer.height
                    color: Shell.theme.surface
                    Rectangle {
                        anchors.top: parent.top
                        anchors.left: parent.left
                        anchors.right: parent.right
                        height: 1
                        color: Shell.theme.accent
                    }
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 1
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "y"
                            from: fxLayer.height; to: 0
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1.0, 0.36, 1.0, 1.0, 1.0] }
                        }
                    }
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 2
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "y"
                            from: 0; to: -fxLayer.height
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1.0, 0.36, 1.0, 1.0, 1.0] }
                        }
                    }
                }
            }
        }
    }

    // ============================================================
    // 2 百叶 blinds：8 层 300ms + 24ms；横条交替从左/右滑入，退回同侧。
    // ============================================================
    Component {
        id: blindsFx
        Item {
            anchors.fill: parent
            Repeater {
                model: fxLayer.srcLayers
                Rectangle {
                    id: block
                    required property int index
                    y: index * fxLayer.height / fxLayer.srcLayers
                    x: (index % 2 === 0 ? -1 : 1) * fxLayer.width
                    width: fxLayer.width
                    height: fxLayer.height / fxLayer.srcLayers
                    color: Shell.theme.surface
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 1
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "x"
                            from: (block.index % 2 === 0 ? -1 : 1) * fxLayer.width
                            to: 0
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 2
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "x"
                            from: 0
                            to: (block.index % 2 === 0 ? -1 : 1) * fxLayer.width
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                }
            }
        }
    }

    // ============================================================
    // 3 对开 doors：2 层 420ms + 60ms；两半从左右合拢，退回两侧。
    // ============================================================
    Component {
        id: doorsFx
        Item {
            anchors.fill: parent
            Repeater {
                model: fxLayer.srcLayers
                Rectangle {
                    id: block
                    required property int index
                    y: 0
                    x: (index === 0 ? -1 : 1) * fxLayer.width / 2
                    width: fxLayer.width / 2
                    height: fxLayer.height
                    color: Shell.theme.surface
                    Rectangle {
                        // 门缝线（内侧边 1px accent）。
                        x: block.index === 0 ? parent.width - 1 : 0
                        width: 1
                        height: parent.height
                        color: Shell.theme.accent
                    }
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 1
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "x"
                            from: (block.index === 0 ? -1 : 1) * fxLayer.width / 2
                            to: 0
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 2
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "x"
                            from: 0
                            to: (block.index === 0 ? -1 : 1) * fxLayer.width / 2
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                }
            }
        }
    }

    // ============================================================
    // 4 光圈 iris：1 层 460ms；圆形从中心扩散覆盖，收缩回中心。
    //    （clip-path circle 的声明式等效：超大圆块 scale 0→1→0。）
    // ============================================================
    Component {
        id: irisFx
        Item {
            anchors.fill: parent
            Rectangle {
                id: disc
                // 直径 2.5×宽：任何纵横比都完整覆盖。
                width: fxLayer.width * 2.5
                height: width
                radius: width / 2
                x: (fxLayer.width - width) / 2
                y: (fxLayer.height - height) / 2
                color: Shell.theme.surface
                scale: 0
                border.width: 2
                border.color: Shell.theme.accent
                SequentialAnimation {
                    running: fxLayer.srcPhase === 1
                    NumberAnimation {
                        target: disc; property: "scale"
                        from: 0; to: 1
                        duration: fxLayer.srcBaseMs
                        easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                    }
                }
                SequentialAnimation {
                    running: fxLayer.srcPhase === 2
                    NumberAnimation {
                        target: disc; property: "scale"
                        from: 1; to: 0
                        duration: fxLayer.srcBaseMs
                        easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                    }
                }
            }
        }
    }

    // ============================================================
    // 5 扫描 scan：1 层 420ms；整幅从上扫入、往下退出，底边带 accent 光带。
    // ============================================================
    Component {
        id: scanFx
        Item {
            anchors.fill: parent
            Item {
                id: panel
                x: 0
                y: -fxLayer.height
                width: fxLayer.width
                height: fxLayer.height
                Rectangle {
                    anchors.fill: parent
                    color: Shell.theme.surface
                }
                Rectangle {
                    // 光带：底边 60px accent 渐变（HTML 60px gradient 等效）。
                    anchors.bottom: parent.bottom
                    anchors.left: parent.left
                    anchors.right: parent.right
                    height: 60
                    gradient: Gradient {
                        GradientStop { position: 0.0; color: Shell.theme.accent }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                    opacity: 0.28
                }
                Rectangle {
                    // 扫描线：底边 2px accent。
                    anchors.bottom: parent.bottom
                    anchors.left: parent.left
                    anchors.right: parent.right
                    height: 2
                    color: Shell.theme.accent
                }
                SequentialAnimation {
                    running: fxLayer.srcPhase === 1
                    NumberAnimation {
                        target: panel; property: "y"
                        from: -fxLayer.height; to: 0
                        duration: fxLayer.srcBaseMs
                        easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                    }
                }
                SequentialAnimation {
                    running: fxLayer.srcPhase === 2
                    NumberAnimation {
                        target: panel; property: "y"
                        from: 0; to: fxLayer.height
                        duration: fxLayer.srcBaseMs
                        easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                    }
                }
            }
        }
    }

    // ============================================================
    // 6 故障 glitch：10 层 200ms + 20ms；横条交替从 ±120% 进，反向退出。
    // ============================================================
    Component {
        id: glitchFx
        Item {
            anchors.fill: parent
            Repeater {
                model: fxLayer.srcLayers
                Rectangle {
                    id: block
                    required property int index
                    y: index * fxLayer.height / fxLayer.srcLayers
                    x: (index % 2 === 0 ? -1.2 : 1.2) * fxLayer.width
                    width: fxLayer.width
                    height: fxLayer.height / fxLayer.srcLayers
                    color: Shell.theme.surface
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 1
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "x"
                            from: (block.index % 2 === 0 ? -1.2 : 1.2) * fxLayer.width
                            to: 0
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 2
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "x"
                            from: 0
                            to: (block.index % 2 === 0 ? 1.2 : -1.2) * fxLayer.width
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                }
            }
        }
    }

    // ============================================================
    // 7 斜切 shards：5 层 330ms + 36ms；竖条从下滑入、往上退出。
    //    （HTML 的 skewX(-10°) 用小角度 rotation 近似——零 JS 纪律下
    //     Matrix4x4 需 JS 构建矩阵；差异登记 docs/frontend_m4_1_uiux.md。）
    // ============================================================
    Component {
        id: shardsFx
        Item {
            anchors.fill: parent
            Repeater {
                model: fxLayer.srcLayers
                Rectangle {
                    id: block
                    required property int index
                    x: index * fxLayer.width / fxLayer.srcLayers
                    y: fxLayer.height
                    width: fxLayer.width / fxLayer.srcLayers
                    height: fxLayer.height + 80
                    // 高出 80px 供小角度倾斜时盖满；动画终点 y=-40 居中。
                    rotation: -6
                    color: Shell.theme.surface
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 1
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "y"
                            from: fxLayer.height; to: -40
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 2
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "y"
                            from: -40; to: -fxLayer.height
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                }
            }
        }
    }

    // ============================================================
    // 8 马赛克 mosaic：24 块 190ms + 12ms；6×4 网格 opacity+scale 浮现/退散。
    // ============================================================
    Component {
        id: mosaicFx
        Item {
            anchors.fill: parent
            Repeater {
                model: fxLayer.srcLayers
                Rectangle {
                    id: block
                    required property int index
                    x: (index % 6) * fxLayer.width / 6
                    y: ((index - index % 6) / 6) * fxLayer.height / 4
                    width: fxLayer.width / 6
                    height: fxLayer.height / 4
                    color: Shell.theme.surface
                    opacity: 0
                    scale: 0.35
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 1
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        ParallelAnimation {
                            NumberAnimation {
                                target: block; property: "opacity"
                                from: 0; to: 1
                                duration: fxLayer.srcBaseMs
                            }
                            NumberAnimation {
                                target: block; property: "scale"
                                from: 0.35; to: 1
                                duration: fxLayer.srcBaseMs
                                easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                            }
                        }
                    }
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 2
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        ParallelAnimation {
                            NumberAnimation {
                                target: block; property: "opacity"
                                from: 1; to: 0
                                duration: fxLayer.srcBaseMs
                            }
                            NumberAnimation {
                                target: block; property: "scale"
                                from: 1; to: 0.35
                                duration: fxLayer.srcBaseMs
                                easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                            }
                        }
                    }
                }
            }
        }
    }

    // ============================================================
    // 9 绽放 bloom：1 层 440ms；旋转 45° 方块从中心放大覆盖、缩小消失。
    // ============================================================
    Component {
        id: bloomFx
        Item {
            anchors.fill: parent
            Rectangle {
                id: petal
                width: fxLayer.width > fxLayer.height ? fxLayer.width : fxLayer.height
                height: width
                x: (fxLayer.width - width) / 2
                y: (fxLayer.height - height) / 2
                rotation: 45
                scale: 0
                color: Shell.theme.surface
                SequentialAnimation {
                    running: fxLayer.srcPhase === 1
                    NumberAnimation {
                        target: petal; property: "scale"
                        from: 0; to: 1.6
                        duration: fxLayer.srcBaseMs
                        easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                    }
                }
                SequentialAnimation {
                    running: fxLayer.srcPhase === 2
                    NumberAnimation {
                        target: petal; property: "scale"
                        from: 1.6; to: 0
                        duration: fxLayer.srcBaseMs
                        easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                    }
                }
            }
        }
    }

    // ============================================================
    // 10 上下对开 split：2 层 380ms + 55ms；上下两半合拢，退回上下。
    // ============================================================
    Component {
        id: splitFx
        Item {
            anchors.fill: parent
            Repeater {
                model: fxLayer.srcLayers
                Rectangle {
                    id: block
                    required property int index
                    x: 0
                    y: (index === 0 ? -1 : 1) * fxLayer.height / 2
                    width: fxLayer.width
                    height: fxLayer.height / 2
                    color: Shell.theme.surface
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 1
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "y"
                            from: (block.index === 0 ? -1 : 1) * fxLayer.height / 2
                            to: 0
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                    SequentialAnimation {
                        running: fxLayer.srcPhase === 2
                        PauseAnimation { duration: block.index * fxLayer.srcStaggerMs }
                        NumberAnimation {
                            target: block; property: "y"
                            from: 0
                            to: (block.index === 0 ? -1 : 1) * fxLayer.height / 2
                            duration: fxLayer.srcBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }
                }
            }
        }
    }

    // ---- 10 个 kind 的 Loader（Idle 销毁，Cover/Reveal 各自激活）----
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 1 && fxLayer.srcPhase !== 0; sourceComponent: curtainFx }
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 2 && fxLayer.srcPhase !== 0; sourceComponent: blindsFx }
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 3 && fxLayer.srcPhase !== 0; sourceComponent: doorsFx }
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 4 && fxLayer.srcPhase !== 0; sourceComponent: irisFx }
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 5 && fxLayer.srcPhase !== 0; sourceComponent: scanFx }
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 6 && fxLayer.srcPhase !== 0; sourceComponent: glitchFx }
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 7 && fxLayer.srcPhase !== 0; sourceComponent: shardsFx }
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 8 && fxLayer.srcPhase !== 0; sourceComponent: mosaicFx }
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 9 && fxLayer.srcPhase !== 0; sourceComponent: bloomFx }
    Loader { anchors.fill: parent; active: fxLayer.srcKind === 10 && fxLayer.srcPhase !== 0; sourceComponent: splitFx }
}
