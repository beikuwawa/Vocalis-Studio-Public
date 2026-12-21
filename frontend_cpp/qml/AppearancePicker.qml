// 外观预览窗（原「选择弹窗」，2026-11-04 改职责）：只剩舞台，没有选项列表。
//
// 选择的入口已经归字段行的 FxComboBox（就地展开，符合下拉直觉）；这里负责
// 「选完想看一眼效果」——由字段行右侧的 ▷ 打开。列表删掉的原因见文件末尾注记。
//
// 规格：settings_preview.html ap-win/ap-stage（宽 560、圆角 13、头部 border-bottom、
// 舞台 144px）。
// fieldKind：0=页面切换 1=选项动画 2=主页签 3=按钮 4=页内切换 5=下拉（6=帧率，无舞台）。
// 零 JS：handler 单赋值；fx 舞台本地状态机（phase 时钟与 Root 同构）。
import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

Popup {
    id: picker
    property string fieldTitle
    property int fieldKind: 0
    property int currentValue: 0
    signal optionActivated(int value)
    // 选项模型由 Shell.appearance.optionModelAt(fieldKind) 内部分派。

    width: Math.min(560, parent ? parent.width - 32 : 560)
    padding: 0
    modal: true
    dim: true
    // Esc 关闭（closePolicy）要求弹窗本身持有活动焦点：KeyPress 只送到活动焦点项，
    // QQuickPopup::keyPressEvent 首行 `if (!hasActiveFocus()) return;`。模态不等于
    // 焦点，缺这一行 Esc 完全无效（2026-10-31 真窗证据 defects_20261031/）。
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    anchors.centerIn: parent

    background: Rectangle {
        radius: 13
        // 不透明底：0.95 的半透明会让底下设置页的行渗出来，弹窗看起来像坏了。
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border
    }

    contentItem: Column {
        // ---- 头部（标题 + 关闭）----
        Item {
            width: parent.width
            height: 46
            Rectangle {
                anchors.fill: parent
                color: Shell.theme.surface
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    color: Shell.theme.border
                }
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                x: 16
                text: picker.fieldTitle
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontBody
                font.weight: Font.DemiBold
                elide: Text.ElideRight
                width: parent.width - 140
            }
            FxButton {
                label: I18n.homeClose
                anchors.right: parent.right
                anchors.rightMargin: 16
                anchors.verticalCenter: parent.verticalCenter
                onActivated: picker.close()
            }
        }

        // ---- 预览舞台区（fieldKind 门控）----
        Item {
            width: parent.width
            height: 144
            visible: picker.fieldKind !== 6

            // ===== fx 舞台（页面切换）：画布 + 迷你页骨架 + 循环播放 =====
            //
            // 2026-11-04 重做：原来只有「一块紫 + 居中文字」，而所有切换效果的遮罩
            // 都是 surface 色——舞台底也是 surface，遮罩直接隐形，预览只剩「页面被
            // 切成两半」，看不出在演什么。现在：① 画布用 surfaceAlt，遮罩才现形；
            // ② 迷你页加标题条和卡片骨架，遮罩经过时有层次；③ 循环播放，不用盯着
            // 一秒钟的动画抓帧。
            Item {
                id: fxStage
                anchors.fill: parent
                visible: picker.fieldKind === 0
                // 对开/百叶这类遮罩效果的子块会画出舞台边界，预览窗没有全屏
                // 遮罩兜底，不裁就会盖到设置面板上（真窗截图实测）。
                clip: true

                readonly property int stageKind: picker.currentValue
                property int stagePhase: 0
                property int stageTick: 0
                readonly property int stageLayers: Shell.fx.tableLayers(stageKind)
                readonly property int stageBaseMs: Shell.fx.tableBaseMs(stageKind)
                readonly property int stageStaggerMs: Shell.fx.tableStaggerMs(stageKind)
                readonly property int stageCoverMs: stageBaseMs + stageStaggerMs * (stageLayers - 1)

                // 画布：比迷你页大一圈，遮罩合拢时白块落在灰底上才看得见。
                Rectangle {
                    id: stageCanvas
                    x: 12
                    y: 8
                    width: parent.width - 24
                    height: 128
                    radius: 12
                    color: Shell.theme.surfaceAlt
                    border.width: 1
                    border.color: Shell.theme.border
                }

                Item {
                    id: pageHost
                    x: stageCanvas.x + 8
                    y: stageCanvas.y + 8
                    width: stageCanvas.width - 16
                    height: stageCanvas.height - 16

                    // fade 预览：只淡迷你页，不淡画布（否则整块舞台一起消失，
                    // 看起来像预览窗闪了一下）。
                    opacity: stageFxLayer.srcFadeMode && stageFxLayer.srcPhase !== 0 ? 0 : 1
                    Behavior on opacity {
                        NumberAnimation {
                            duration: fxStage.stageBaseMs
                            easing { type: Easing.BezierSpline; bezierCurve: [0.22, 1, 0.36, 1, 1, 1] }
                        }
                    }

                    Rectangle {
                        id: pageA
                        anchors.fill: parent
                        radius: 9
                        color: Shell.theme.surface
                        border.color: Shell.theme.border
                        visible: fxStage.stageTick % 2 === 0

                        // 迷你页骨架：标题 + 一张通栏卡 + 两张半宽卡。
                        // 只有纯色块时，遮罩经过没有任何可读线条，看不出「翻页」。
                        Text {
                            x: 14
                            y: 11
                            text: I18n.navHome
                            color: Shell.theme.accentText
                            font.pixelSize: Shell.theme.fontCaption
                            font.weight: Font.DemiBold
                        }
                        Rectangle {
                            x: 14
                            y: 36
                            width: parent.width - 28
                            height: 34
                            radius: 6
                            color: Shell.theme.tint
                        }
                        Rectangle {
                            x: 14
                            y: 78
                            width: (parent.width - 40) / 2
                            height: 26
                            radius: 6
                            color: Shell.theme.surfaceAlt
                        }
                        Rectangle {
                            x: 14 + (parent.width - 40) / 2 + 12
                            y: 78
                            width: (parent.width - 40) / 2
                            height: 26
                            radius: 6
                            color: Shell.theme.surfaceAlt
                        }
                    }

                    Rectangle {
                        id: pageB
                        anchors.fill: parent
                        radius: 9
                        color: Shell.theme.surface
                        border.color: Shell.theme.border
                        visible: fxStage.stageTick % 2 === 1

                        Text {
                            x: 14
                            y: 11
                            text: I18n.navAudio
                            color: Shell.theme.accentText
                            font.pixelSize: Shell.theme.fontCaption
                            font.weight: Font.DemiBold
                        }
                        Rectangle {
                            x: 14
                            y: 36
                            width: parent.width - 28
                            height: 34
                            radius: 6
                            color: Shell.theme.tint
                        }
                        Rectangle {
                            x: 14
                            y: 78
                            width: (parent.width - 40) / 2
                            height: 26
                            radius: 6
                            color: Shell.theme.surfaceAlt
                        }
                        Rectangle {
                            x: 14 + (parent.width - 40) / 2 + 12
                            y: 78
                            width: (parent.width - 40) / 2
                            height: 26
                            radius: 6
                            color: Shell.theme.surfaceAlt
                        }
                    }

                    // FX 层（src 属性整体重绑本地状态机；fade 由迷你页透明度承载）。
                    PageFxLayer {
                        id: stageFxLayer
                        anchors.fill: parent
                        srcKind: fxStage.stageKind
                        srcPhase: fxStage.stagePhase
                        srcLayers: fxStage.stageLayers
                        srcBaseMs: fxStage.stageBaseMs
                        srcStaggerMs: fxStage.stageStaggerMs
                        srcCoverMs: fxStage.stageCoverMs
                        srcFadeMode: fxStage.stageKind === 0
                    }
                }

                // 循环时钟：open 期间一直演（观察者不需要掐点抓帧）。
                // 节奏 = 停 420 → 遮罩合拢 → 遮罩退开 → 换页 → 停 260。
                // 条件用 fieldKind 而不是 stageKind：stageKind 是「哪种效果」
                // （0=Fade），拿它当「是不是页面切换字段」会让除淡入淡出外的
                // 所有效果都不播（2026-11-04 实测四张截图一模一样）。
                SequentialAnimation {
                    running: picker.opened && picker.fieldKind === 0
                    loops: Animation.Infinite
                    PauseAnimation { duration: 420 }
                    ScriptAction { script: fxStage.stagePhase = 1 }
                    PauseAnimation { duration: fxStage.stageCoverMs }
                    ScriptAction { script: fxStage.stagePhase = 2 }
                    PauseAnimation { duration: fxStage.stageCoverMs + 120 }
                    ScriptAction { script: {
                        fxStage.stagePhase = 0
                        fxStage.stageTick++
                    } }
                    PauseAnimation { duration: 260 }
                }
            }

            // ===== sw 舞台（选项动画）：等分选择器演示 =====
            OptionSwitcher {
                id: optionDemo
                anchors.centerIn: parent
                visible: picker.fieldKind === 1
                count: 2
                labels: [I18n.navHome, I18n.navAudio]
                mode: picker.currentValue
                onActivated: picker.optionActivated(index)
            }
            // 自动往返：只有静态摆着的话，这页永远看不出「果冻」和「墨水」的区别。
            Timer {
                interval: 1400
                running: picker.opened && picker.fieldKind === 1
                // 打开即先切一次：否则前 1.4 秒画面完全静止（实测三帧同哈希）。
                triggeredOnStart: true
                repeat: true
                onTriggered: optionDemo.currentIndex =
                             optionDemo.currentIndex === 0 ? 1 : 0
            }

            // ===== tabs 舞台（主页签模式演示）=====
            Item {
                id: navStage
                anchors.fill: parent
                visible: picker.fieldKind === 2
                clip: true
                property int demoSelected: 0
                NavTabBar {
                    anchors.centerIn: parent
                    // 页签栏是 7×108=756 的自然宽，舞台只有 560：整体按比例缩，
                    // 否则它会横穿弹窗、盖到设置面板上（2026-11-04 真窗实测）。
                    scale: Math.min(1, (navStage.width - 32) / implicitWidth)
                    mode: picker.currentValue
                    selectedIndex: navStage.demoSelected
                    onTriggered: function (index) { navStage.demoSelected = index }
                }
            }
            // 自动轮换全部页签：弹性/扫光/水波都是「切换瞬间」才有的效果。
            Timer {
                interval: 1400
                running: picker.opened && picker.fieldKind === 2
                // 打开即先切一次：否则前 1.4 秒画面完全静止（实测三帧同哈希）。
                triggeredOnStart: true
                repeat: true
                onTriggered: navStage.demoSelected =
                             (navStage.demoSelected + 1) % Shell.pageLabels.length
            }

            // ===== btn 舞台（按钮式样展示）=====
            Item {
                anchors.centerIn: parent
                visible: picker.fieldKind === 3
                FxButton {
                    anchors.centerIn: parent
                    label: I18n.homeOpen
                    mode: picker.currentValue
                    // 四种式样都是「hover 前后」的差别，静态摆着看不出来。
                    demoHot: btnHoverTimer.on
                }
            }
            Timer {
                id: btnHoverTimer
                property bool on: false
                interval: 900
                running: picker.opened && picker.fieldKind === 3
                // 打开即先切一次：否则前 1.4 秒画面完全静止（实测三帧同哈希）。
                triggeredOnStart: true
                repeat: true
                onTriggered: btnHoverTimer.on = !btnHoverTimer.on
            }

            // ===== swp 舞台（页内切换）：InnerSwap 演示 =====
            Item {
                anchors.centerIn: parent
                visible: picker.fieldKind === 4
                InnerSwap {
                    id: swapDemo
                    mode: picker.currentValue
                    anchors.centerIn: parent
                }
            }
            // 自动往返：页内切换（滑动/推入/翻转/擦除…）只有「换内容」时才演。
            // 三页轮着走，能看出六个模式在「不同内容」上的差别。
            Timer {
                interval: 1600
                running: picker.opened && picker.fieldKind === 4
                // 打开即先切一次：否则前 1.4 秒画面完全静止（实测三帧同哈希）。
                triggeredOnStart: true
                repeat: true
                onTriggered: swapDemo.currentIndex = (swapDemo.currentIndex + 1) % 3
            }

            // ===== dd 舞台（下拉动画）：FxComboBox 开合演示 =====
            Item {
                anchors.centerIn: parent
                visible: picker.fieldKind === 5
                FxComboBox {
                    id: ddDemo
                    label: ddDemo.model[ddDemo.currentIndex]
                    model: [I18n.navHome, I18n.navAudio, I18n.navTools]
                    mode: picker.currentValue
                    onActivated: function (index) { currentIndex = index }  // 演示位无外部绑定，自接回写
                    anchors.centerIn: parent
                }
            }
        }

        // 选项列表已移除（2026-11-04）：选择改由字段行的 FxComboBox 直接完成，
        // 这个弹窗只剩「看一眼效果」一个职责。列表留着会跟下拉抢同一个动作，
        // 而且它是「点值框 → 再点一行」两步交互的根源。
        //
        // 底部留白：舞台直接贴边会显得像被裁断。
        Item { width: parent.width; height: 12 }
    }
}
