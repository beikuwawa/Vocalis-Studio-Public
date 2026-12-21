// 液态玻璃（移植自 reference_glass，原始实现 HuskarUI HusLiquidGlass，MIT）。
//
// 用法：给一张卡片垫底，sourceItem 指向 GlassBackdrop.layer（Root 里那层装饰背景）。
// 着色器按本 item 在 sourceItem 中的位置取一块略大的源区，做 SDF 法线折射、
// 色散、边缘高光与焦散；圆角由着色器自己裁（父卡片无需 clip）。
//
// 纪律：
// - 每实例一个 ShaderEffectSource（FBO）。只给真正的「卡片」用，
//   列表 delegate 里不要用（ListCard 用免 shader 的玻璃-lite）。
// - sourceItem 为空时整层不可见，调用方应同时画不透明兜底底色。
import QtQuick

Item {
    id: control
    required property Item sourceItem

    property real cornerRadius: 24
    property real refraction: 0.055
    property real bevelDepth: 0.16
    property real bevelWidth: 0.06
    property real frost: 0.12
    property bool animated: true
    property real specularIntensity: 1.0
    property real tiltX: 0.0
    property real tiltY: 0.0
    property real magnify: 1.0
    property real dispersion: 0.09
    property color tintColor: "#F4F7FB"
    property real tintStrength: 0.07
    // 透视板专用：本层最终落在屏幕上的矩形（位置+尺寸）交给 grabProxy。
    // 抓取区按代理矩形来，片元里的 uv 偏移换算到屏幕就是真实落点——背景不会错位糊掉；
    // 斜面/圆角半径仍按本 item 的平面像素，读起来才是「一块有厚度的板」而不是贴图。
    property Item grabProxy: null
    // 滚动重算钩子：抓取框是 mapToItem 算出来的绝对矩形，而 mapToItem 不是可通知
    // 依赖（官方：它只是个函数调用），页面一滚，矩形还留在滚动前的位置——卡片滚到
    // 视口外那一段采不到背景，画出来就是一条黑带。宿主把「会随滚动变的量」绑进来
    // （如 ScrollView 滚动条的 position），这里读一次就把它变成 sourceRect 的依赖。
    property real recomputeTick: 0.0

    readonly property real __srcScale: {
        const magnifyPad = Math.max(1.0 / Math.max(control.magnify, 0.001), 1.0)
        const refrPad = 1.0 + 2.0 * (control.refraction + control.bevelDepth)
        return Math.max(magnifyPad, refrPad, 1.1)
    }

    ShaderEffectSource {
        id: __source
        anchors.fill: parent
        sourceItem: control.sourceItem
        visible: false
        live: true
        sourceRect: {
            // 先读一次钩子：它本身不参与算术，作用只是给这条绑定挂上「滚动变了」的依赖。
            const tick = control.recomputeTick
            // 代理与本 item 同一个父项（透视板内部），用局部位差换坐标既准确
            // 又能让 x/y/width/height 的变化真正触发这条 binding 重算。
            const g = control.grabProxy
            const w = g ? g.width : control.width
            const h = g ? g.height : control.height
            const p = control.mapToItem(control.sourceItem,
                                        g ? g.x - control.x : 0,
                                        g ? g.y - control.y : 0)
            const padX = w * (control.__srcScale - 1.0) * 0.5
            const padY = h * (control.__srcScale - 1.0) * 0.5
            // 采样框必须落在源纹理内，且尺寸不能超过源。两种越界都会采到黑：
            //   - 位置越界（贴边 / 页面滚动后）：p 变负或超出右下边界；
            //   - 尺寸越界：卡片比窗口还高时，抓取区比背景层大，多出来的部分
            //     没有像素（标注页的 ASR 卡就是这样，下半截整片黑）。
            // 尺寸被夹小后 uv 仍按 0..1 归一化，背景纹理会被轻微拉伸——渐变和
            // 网格看不出变形，比一条黑边好。
            const sw = control.sourceItem ? control.sourceItem.width : 0
            const sh = control.sourceItem ? control.sourceItem.height : 0
            const rw = sw > 0 ? Math.min(w * control.__srcScale, sw)
                              : w * control.__srcScale
            const rh = sh > 0 ? Math.min(h * control.__srcScale, sh)
                              : h * control.__srcScale
            const x = Math.max(0, Math.min(p.x - padX, Math.max(0, sw - rw)))
            const y = Math.max(0, Math.min(p.y - padY, Math.max(0, sh - rh)))
            return Qt.rect(x, y, rw, rh)
        }
    }

    ShaderEffect {
        id: effect
        anchors.fill: parent

        property var source: __source
        property vector2d resolution: Qt.vector2d(control.width, control.height)
        property real refraction: control.refraction
        property real bevelDepth: control.bevelDepth
        property real bevelWidth: control.bevelWidth
        property real frost: control.frost
        property real radius: control.cornerRadius
        property real specularIntensity: control.specularIntensity
        property real tiltX: control.tiltX
        property real tiltY: control.tiltY
        property real magnify: control.magnify
        property real dispersion: control.dispersion
        property color tintColor: control.tintColor
        property real tintStrength: control.tintStrength
        property real iTime

        NumberAnimation on iTime {
            // 本层不可见时必须停：无限动画不看可见性，一张被藏起来的玻璃
            // （例如收起的「新建项目」面板）会把整个程序顶到满帧常绘。
            running: control.animated && control.visible && control.specularIntensity > 0.0
            loops: Animation.Infinite
            from: 0
            to: 360000
            duration: 360000000
        }

        vertexShader: Qt.resolvedUrl("shaders/husliquidglass.vert.qsb")
        fragmentShader: Qt.resolvedUrl("shaders/liquid_glass.frag.qsb")
        onStatusChanged: if (status === ShaderEffect.Error)
                             console.error("LiquidGlass shader:", log)
    }
}
