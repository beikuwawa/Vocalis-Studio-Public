// 流水线（参考 GUIDE §3.3）：标题行 + 四张阶段卡 + 中间细箭头。
//
// 卡片数据来自各阶段控制器（Shell.annotate / Shell.dataset / Shell.training /
// Shell.infer 的 stageValue / stageMeta / stageState）；点击切页仍由 Shell.fx
// 走既有页间过场。失败态预览只点亮当前页那张卡。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

ColumnLayout {
    id: pipeline
    property int currentIndex: 0

    Layout.fillWidth: true
    spacing: Shell.theme.spaceSm

    RowLayout {
        Layout.fillWidth: true
        spacing: Shell.theme.spaceSm

        I18nText {
            catalogKey: "flow.pipeline.title"
            font.pixelSize: Shell.theme.fontSubtitle
            font.weight: Font.DemiBold
        }
        I18nText {
            catalogKey: "flow.pipeline.hint"
            font.pixelSize: Shell.theme.fontCaption
            color: Shell.theme.textSecondary
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
        I18nText {
            catalogKey: "flow.pipeline.autosave"
            font.pixelSize: Shell.theme.fontCaption
            color: Shell.theme.textSecondary
        }
    }

    // 主页签动画：01/02/03/04 的选中指示器。此前 NavTabBar 只在外观预览窗里
    // 实例化，真实流程条的 1234 完全不吃这个设置（2026-11-04 澄清后接上）。
    // elastic(0) 弹性滑动 / sweep(1) 瞬移 / ripple(2) 更快滑动 + 波纹曲线。
    Item {
        Layout.fillWidth: true
        Layout.preferredHeight: 3
        Rectangle {
            id: stageIndicator
            objectName: "stageIndicator"
            width: parent.width / 4
            height: 3
            radius: 1.5
            color: Shell.theme.accent
            x: 0
            // 每页的 PipelineRow 是新实例、currentIndex 是常量，Behavior on x
            // 永远不触发。改成「进场即播一次」的显式动画，mainTab 三式才真可见。
            SequentialAnimation {
                running: pipeline.currentIndex > 0
                PauseAnimation { duration: 60 }  // 等布局算出 pipeline.width
                NumberAnimation {
                    target: stageIndicator
                    property: "x"
                    from: 0
                    to: pipeline.currentIndex * (pipeline.width / 4)
                    duration: Shell.appearance.mainTab === 1 ? 0
                              : (Shell.appearance.mainTab === 2 ? 200 : 260)
                    easing {
                        type: Easing.BezierSpline
                        bezierCurve: Shell.appearance.mainTab === 2
                                     ? [0.23, 1, 0.32, 1, 1, 1]
                                     : [0.34, 1.3, 0.64, 1, 1, 1]
                    }
                }
            }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 0

        StageCard {
            objectName: "stageCard1"
            stageText: "01"
            titleKey: "flow.stage.asr"
            valueText: Shell.annotate.stageValue
            metaText: Shell.annotate.stageMeta
            state: Shell.annotate.stageState
            selected: pipeline.currentIndex === 0
            failed: Shell.failurePreview && pipeline.currentIndex === 0
            Layout.fillWidth: true
            onActivated: Shell.fx.requestPage(1)
        }
        Arrow { }
        StageCard {
            objectName: "stageCard2"
            stageText: "02"
            titleKey: "flow.stage.dataset"
            valueText: Shell.dataset.stageValue
            metaText: Shell.dataset.stageMeta
            state: Shell.dataset.stageState
            selected: pipeline.currentIndex === 1
            failed: Shell.failurePreview && pipeline.currentIndex === 1
            Layout.fillWidth: true
            onActivated: Shell.fx.requestPage(2)
        }
        Arrow { }
        StageCard {
            objectName: "stageCard3"
            stageText: "03"
            titleKey: "flow.stage.training"
            valueText: Shell.training.stageValue
            metaText: Shell.training.stageMeta
            state: Shell.training.stageState
            selected: pipeline.currentIndex === 2
            failed: Shell.failurePreview && pipeline.currentIndex === 2
            Layout.fillWidth: true
            onActivated: Shell.fx.requestPage(3)
        }
        Arrow { }
        StageCard {
            objectName: "stageCard4"
            stageText: "04"
            titleKey: "flow.stage.infer"
            valueText: Shell.infer.stageValue
            metaText: Shell.infer.stageMeta
            state: Shell.infer.stageState
            selected: pipeline.currentIndex === 3
            failed: Shell.failurePreview && pipeline.currentIndex === 3
            Layout.fillWidth: true
            onActivated: Shell.fx.requestPage(4)
        }
    }

    component Arrow: Text {
        Layout.preferredWidth: 28
        horizontalAlignment: Text.AlignHCenter
        text: "→"
        color: Shell.theme.textDisabled
        font.pixelSize: Shell.theme.fontSubtitle
    }
}
