// 透视板：**同一个相机**下的 3D 投影板，分四层画（影子/厚度 → 玻璃面 → 内容面）。
//
// 做法（按「先定视点、再投影、最后画」的顺序）：
// 1. 相机固定在画面中心正后方（z=0 朝 +Z 看），焦距 = camBack，于是 z=camBack 处 1px=1px；
// 2. 每块卡是 3D 空间里的一块矩形平面：左列共用同一个墙角度，右列共用镜像的那个角度，
//    所以同一侧所有平行边都收敛到**同一个灭点**——不再是一块卡一个视点；
// 3. 把所有角点过同一个针孔投影得到屏幕坐标，再按投影结果画侧面（Shape）、玻璃与内容。
//
// 玻璃为什么必须单独一层（2026-11-03 定案）：把「卡片+玻璃」整张烘成纹理再变形时，
// 玻璃着色器采样的是**变形前**那块屏幕区域，落地后折射对不上位置，看着就是一层糊灰。
// 现在玻璃只按平面尺寸画一张，但抓取背景用 faceAnchor（投影后的面框矩形，真实屏幕位置），
// 于是透过梯形看到的是它脚下真正的背景；卡片自身改成 slabHosted（透明底、只留文字图标），
// 内容继续走同一条顶点投影叠在玻璃之上。
//
// 着色器重编译（改了 .vert/.frag 必须跑，产物入库）：
//   qsb --glsl "440,130,300 es" --hlsl 50 --msl 12 -o projective.vert.qsb projective.vert
//   qsb --glsl "440,130,300 es" --hlsl 50 --msl 12 -o projective.frag.qsb projective.frag
import QtQuick
import QtQuick.Shapes
import Vocalis 1.0

Item {
    id: slab

    default property alias content: surface.data

    // 2D 布局槽（只用来定位 3D 中心，不再直接当屏幕矩形）。
    property real slotX: 0
    property real slotY: 0
    property real slotW: 240
    property real slotH: 144
    property real vpX: 0
    property real vpY: 0

    // 本侧墙的偏转角（度）。左列传负、右列传正：外缘靠近、内缘退远。
    property real yaw: 0
    property real camBack: 900
    // 视点在画面正中：两侧都朝中线退远——越靠外越近（更大），越靠中间越远（更小）。
    // depthBias 把整面墙整体后推一点，保证最大的外侧卡片不会放大到越出窗口。
    property real depthPerX: 0.35
    property real depthBias: 150

    property real thickness: 34
    property real pad: 56

    // ---- 玻璃面板：由本板统一画，板上的卡片用 slabHosted 只留内容 ----
    property bool glass: true
    property real faceRadius: Shell.theme.radiusLg
    readonly property bool faceDark: Shell.theme.bg.hslLightness < 0.5
    // 有色玻璃：染色跟着强调色的 accent_tint 走。用冷色（如淡蓝）会把暖底染成灰，
    // 这也是之前「玻璃不实、发灰」的直接原因之一。
    property color faceTint: faceDark ? "#FFFFFF" : Shell.theme.tint
    // 边缘染色强度（着色器的 tint 按 1-bevel 走，所以它只染到靠边那一圈）。
    property real faceTintStrength: faceDark ? 0.26 : 0.16
    // 板身染色：真实有色玻璃是「体淡、边浓」，边缘浓靠上面那项，体淡靠这一层平铺。
    property real faceBodyStrength: faceDark ? 0.16 : 0.26
    property real faceRefraction: 0.045
    // 斜面与折射唇的绝对宽度（平面像素）：着色器按 min(宽,高) 的比例算，
    // 大板（半屏宽的个人资料/最近项目）会被放大成一圈肥白边，这里按像素封顶。
    property real faceBevelPx: 10
    property real faceLipPx: 26
    readonly property real faceShortSide: Math.max(1, Math.min(slotW, slotH))
    property real faceBevelDepth: Math.min(0.119, faceLipPx / faceShortSide)
    // 亮带（斜面）宽度＝上面按像素封顶的结果：透视后这条带就是「板的厚度」的读数。
    property real faceBevelWidth: Math.min(0.060, faceBevelPx / faceShortSide)
    // 磨砂留 0：着色器里 frost>0 会打开 8 次额外采样（blurPx>0.05 即整块板都跑），
    // 而 2px 的模糊在本网格背景上几乎看不出来；液态感靠折射 + 边缘高光 + 板上光/体色。
    // （参考实现 HusLiquidGlass 的这一项也是 0。）
    property real faceFrost: 0.0
    property real faceDispersion: 0.08
    property real faceSpecular: 1.25
    // 页面滚动时重算玻璃抓取框：宿主绑 ScrollView 滚动条的 position（有类型、可通知）。
    // 不接这一下，滚出视口的那一段采不到背景 → 卡底一条黑带（见 LiquidGlass 注释）。
    property real recomputeTick: 0.0

    readonly property real focal: camBack

    readonly property real cx3: slotX + slotW / 2 - vpX
    readonly property real cy3: -(slotY + slotH / 2 - vpY)
    // 到中线的距离越小 → 越远；贴外缘 → 越近
    readonly property real cz3: camBack + depthBias
                                + depthPerX * (vpX - Math.abs(slotX + slotW / 2 - vpX))

    // 卡片平面上 (u, v)（像素）经「墙面转角 + 针孔投影」后的屏幕偏移（相对视点）。
    function projPoint(u, v, backOffset) {
        var th = yaw * Math.PI / 180
        var cs = Math.cos(th), sn = Math.sin(th)
        var x0 = u, y0 = -v, z0 = backOffset || 0   // 局部 v 屏幕向下 → 3D y 向上
        // 只绕 Y（墙角度）；X 轴俯仰按你的要求去掉，垂直方向不再倾斜。
        var X = cx3 + x0 * cs + z0 * sn
        var Y = cy3 + y0
        var Z = cz3 - x0 * sn + z0 * cs
        return Qt.vector2d(focal * X / Z, -focal * Y / Z)
    }

    // 一次算齐前后八个角 + 包围盒（包围盒只用来定宿主条目的大小与本地点）。
    readonly property var geom: {
        var w = slotW, h = slotH, t = thickness
        var f = [projPoint(-w / 2, -h / 2), projPoint(w / 2, -h / 2),
                 projPoint(w / 2, h / 2), projPoint(-w / 2, h / 2)]
        var b = [projPoint(-w / 2, -h / 2, t), projPoint(w / 2, -h / 2, t),
                 projPoint(w / 2, h / 2, t), projPoint(-w / 2, h / 2, t)]
        var minX = Math.min(f[0].x, f[1].x, f[2].x, f[3].x, b[0].x, b[1].x, b[2].x, b[3].x)
        var maxX = Math.max(f[0].x, f[1].x, f[2].x, f[3].x, b[0].x, b[1].x, b[2].x, b[3].x)
        var minY = Math.min(f[0].y, f[1].y, f[2].y, f[3].y, b[0].y, b[1].y, b[2].y, b[3].y)
        var maxY = Math.max(f[0].y, f[1].y, f[2].y, f[3].y, b[0].y, b[1].y, b[2].y, b[3].y)
        return { front: f, back: b, minX: minX, minY: minY, maxX: maxX, maxY: maxY }
    }

    // 板内局部坐标（视点偏移 → 宿主条目坐标）
    function local(p) { return Qt.vector2d(p.x - geom.minX + pad, p.y - geom.minY + pad) }

    // 四角的插值权重 w = Z/focal（**深度本身，不是 1/Z**）：顶点着色器把它写进
    // gl_Position 的齐次分量，GPU 按 Σ(λA/w)/Σ(λ/w) 插值纹理坐标，取 Z 才正好等于
    // 真单应（1180 窗口下 5 个采样点逐点核对：w=Z 全对，w=1/Z 中线偏 8% 板宽，
    // 且方向相反——内容朝远侧鼓起来，梯形对角线上还会出现折痕）。
    readonly property vector4d cornerW: {
        var sn = Math.sin(yaw * Math.PI / 180)
        var zLeft = cz3 + (slotW / 2) * sn     // u=-w：绕 Y 后这一侧更远
        var zRight = cz3 - (slotW / 2) * sn    // u=+w：这一侧更近
        return Qt.vector4d(zLeft / focal, zRight / focal, zRight / focal, zLeft / focal)
    }

    readonly property var frontQuad: [local(geom.front[0]), local(geom.front[1]),
                                      local(geom.front[2]), local(geom.front[3])]

    // 内容层的命中矩阵：把 surface 自己的 (u,v) 映到「板内局部坐标减去 pad」，
    // 也就是 frontQuad 用的同一套针孔投影，只是写成 3×3 单应让 Qt 自己反变换。
    // 推导（与 projPoint 逐项对齐）：
    //   X = cx3 - (W/2)cos + u·cos,  Z = cz3 + (W/2)sin - u·sin,  Y = cy3 + H/2 - v
    //   x_out = focal·X/Z - minX,     y_out = -focal·Y/Z - minY
    // 分母进 m41/m44，分子的常数项进 m14/m24，minX/minY 乘分母补到 m11/m21。
    // ⚠ 一份几何、两处表达：改 projPoint 必须同时改这里，否则命中与画面分家。
    // 配套要求见 surface：transformOrigin 必须是 Item.TopLeft，否则 QML 会以中心
    // 为原点做变换，画面整体偏移（默认值是 Center）。
    readonly property matrix4x4 faceMatrix: {
        var th = yaw * Math.PI / 180
        var cs = Math.cos(th), sn = Math.sin(th)
        var Xc = cx3 - (slotW / 2) * cs
        var Yc = cy3 + slotH / 2
        var Q = cz3 + (slotW / 2) * sn
        return Qt.matrix4x4(
                    focal * cs + geom.minX * sn, 0, 0, focal * Xc - geom.minX * Q,
                    geom.minY * sn, focal, 0, -focal * Yc - geom.minY * Q,
                    0, 0, 1, 0,
                    -sn, 0, 0, Q)
    }
    readonly property var backQuad: [local(geom.back[0]), local(geom.back[1]),
                                     local(geom.back[2]), local(geom.back[3])]
    readonly property var frontLoop: frontQuad.concat([frontQuad[0]])
    readonly property var faceTop: [frontQuad[0], frontQuad[1], backQuad[1], backQuad[0], frontQuad[0]]
    readonly property var faceRight: [frontQuad[1], frontQuad[2], backQuad[2], backQuad[1], frontQuad[1]]
    readonly property var faceBottom: [frontQuad[2], frontQuad[3], backQuad[3], backQuad[2], frontQuad[2]]
    readonly property var faceLeft: [frontQuad[3], frontQuad[0], backQuad[0], backQuad[3], frontQuad[3]]

    // 投影后的面框矩形（板内局部坐标）＝这块玻璃在屏幕上真正的落点。
    readonly property real faceMinX: Math.min(frontQuad[0].x, frontQuad[1].x,
                                             frontQuad[2].x, frontQuad[3].x)
    readonly property real faceMaxX: Math.max(frontQuad[0].x, frontQuad[1].x,
                                             frontQuad[2].x, frontQuad[3].x)
    readonly property real faceMinY: Math.min(frontQuad[0].y, frontQuad[1].y,
                                             frontQuad[2].y, frontQuad[3].y)
    readonly property real faceMaxY: Math.max(frontQuad[0].y, frontQuad[1].y,
                                             frontQuad[2].y, frontQuad[3].y)

    // 影子：平面矩形外扩 grow 后投影，再整体下落 dy —— 轮廓跟着梯形走，
    // 不像卡片自己画的那圈矩形阴影（一变形就成了斜切的黑框）。三层规格同 CardShadow。
    function dropQuad(grow, dy) {
        var w = slab.slotW / 2 + grow, h = slab.slotH / 2 + grow
        var q = [local(projPoint(-w, -h)), local(projPoint(w, -h)), local(projPoint(w, h)),
                 local(projPoint(-w, h)), local(projPoint(-w, -h))]
        return q.map(function (p) { return Qt.vector2d(p.x, p.y + dy) })
    }

    width: geom.maxX - geom.minX + 2 * pad
    height: geom.maxY - geom.minY + 2 * pad
    x: vpX + geom.minX - pad
    y: vpY + geom.minY - pad

    // 高光动画只在指针停在这块板上时跑。iTime 是无限循环动画，只要它在跑，
    // Qt 就一直要新帧、整页满帧重绘（官方文档：live 不会导致连续重绘，动画才会）；
    // 换来的是光方向 ±3% 的慢漂，不值得常态付费。
    // 注意：这里**没有**用 containmentMask 收束到梯形——实测（qml 运行时探针）
    // 赋 `var` 数组或一个 Shape 都只让 contains() 退化成包围盒（Qt 6.7.3 会报
    // "Unable to assign QJSValue to QObject*"），留着只会给人「已按梯形判定」的假象。
    // 因此悬停判定范围是本板包围盒；内容层的命中由 surface 的 transform 精确到梯形。
    HoverHandler { id: slabHover }

    // ---- 第 1 层：影子 + 侧面厚度 +（无背景层时的）实心兜底面 ----
    Shape {
        width: slab.width
        height: slab.height
        ShapePath {
            fillColor: Qt.alpha(Shell.theme.shadowColor, 0.045)
            strokeColor: "transparent"
            PathPolyline { path: slab.dropQuad(2, 6) }
        }
        ShapePath {
            fillColor: Qt.alpha(Shell.theme.shadowColor, 0.030)
            strokeColor: "transparent"
            PathPolyline { path: slab.dropQuad(5, 11) }
        }
        ShapePath {
            fillColor: Qt.alpha(Shell.theme.shadowColor, 0.018)
            strokeColor: "transparent"
            PathPolyline { path: slab.dropQuad(8, 17) }
        }
        // 独立页/测试里背景层为空 → 玻璃层不画，兜底一张实心梯形板面。
        ShapePath {
            fillColor: GlassBackdrop.layer ? "transparent" : Shell.theme.surface
            strokeColor: "transparent"
            PathPolyline { path: slab.frontLoop }
        }
        // 四个侧面：顶/右/底/左，近侧的被正面盖住，只露远侧那一条＝厚度。
        ShapePath {
            fillColor: Qt.darker(Shell.theme.surface, 1.28)
            strokeColor: "transparent"
            PathPolyline { path: slab.faceTop }
        }
        ShapePath {
            fillColor: Qt.darker(Shell.theme.surface, 2.05)
            strokeColor: "transparent"
            PathPolyline { path: slab.faceRight }
        }
        ShapePath {
            fillColor: Qt.darker(Shell.theme.surface, 2.40)
            strokeColor: "transparent"
            PathPolyline { path: slab.faceBottom }
        }
        ShapePath {
            fillColor: Qt.darker(Shell.theme.surface, 2.20)
            strokeColor: "transparent"
            PathPolyline { path: slab.faceLeft }
        }
    }

    // ---- 第 2 层：玻璃面 ----
    // 画在平面尺寸上（圆角半径、斜面宽度都是「板自己的物理像素」），
    // 但背景抓取交给 faceAnchor＝投影后的面框矩形，所以折射看到的是落点下的真背景。
    Item {
        id: glassHost
        x: slab.pad
        y: slab.pad
        width: slab.slotW
        height: slab.slotH

        LiquidGlass {
            id: glassLayer
            anchors.fill: parent
            visible: slab.glass && !!GlassBackdrop.layer
            sourceItem: GlassBackdrop.layer
            grabProxy: faceAnchor
            recomputeTick: slab.recomputeTick
            cornerRadius: slab.faceRadius
            refraction: slab.faceRefraction
            bevelDepth: slab.faceBevelDepth
            bevelWidth: slab.faceBevelWidth
            frost: slab.faceFrost
            dispersion: slab.faceDispersion
            specularIntensity: slab.faceSpecular
            animated: slabHover.hovered
            tintColor: slab.faceTint
            tintStrength: slab.faceTintStrength
        }

        Rectangle {
            anchors.fill: parent
            radius: slab.faceRadius
            color: slab.faceTint
            opacity: slab.faceBodyStrength
            visible: slab.glass && !!GlassBackdrop.layer
        }

        // 板身明暗：上缘受光、下缘落影。没有它，玻璃就是一块均匀的色片，
        // 「有体积」只能靠边缘那圈亮带撑，读起来像贴纸。
        Rectangle {
            anchors.fill: parent
            radius: slab.faceRadius
            visible: slab.glass && !!GlassBackdrop.layer
            gradient: Gradient {
                orientation: Gradient.Vertical
                GradientStop {
                    position: 0.0
                    color: slab.faceDark ? "#30FFFFFF" : "#5CFFFFFF"
                }
                GradientStop { position: 0.42; color: "#00FFFFFF" }
                GradientStop { position: 0.80; color: "#00FFFFFF" }
                GradientStop {
                    position: 1.0
                    color: slab.faceDark ? "#00000000"
                                         : Qt.alpha(Shell.theme.shadowColor, 0.06)
                }
            }
        }

        Item {
            id: faceAnchor
            x: slab.faceMinX - slab.pad
            y: slab.faceMinY - slab.pad
            width: slab.faceMaxX - slab.faceMinX
            height: slab.faceMaxY - slab.faceMinY
            visible: false
        }
    }

    ShaderEffectSource {
        id: glassSource
        sourceItem: glassHost
        hideSource: true
        live: true
        // 绝不开 recursive：官方文档写明 live + recursive 会让场景图连续重绘
        // （它是给「自己依赖自己」的场景用的，这里只是嵌套抓一张玻璃层，不需要）。
        // 本机实测：开着它首页空闲 112fps 连续出帧，关掉后掉到 ~8fps。
    }

    ShaderEffect {
        width: slab.width
        height: slab.height
        visible: slab.glass
        property variant source: glassSource
        property vector2d c0: slab.frontQuad[0]
        property vector2d c1: slab.frontQuad[1]
        property vector2d c2: slab.frontQuad[2]
        property vector2d c3: slab.frontQuad[3]
        property vector4d wq: slab.cornerW
        vertexShader: Qt.resolvedUrl("shaders/projective.vert.qsb")
        fragmentShader: Qt.resolvedUrl("shaders/projective.frag.qsb")
        onStatusChanged: if (status === ShaderEffect.Error)
                             console.warn("slab glass warp failed:", statusString)
    }

    // ---- 第 3 层：内容（文字/图标/按钮，透明底）----
    // 命中修正（2026-11-04）：内容被烘进纹理再由着色器摆成梯形，但 Qt 的指针命中走
    // Item::contains() 的未变形几何（官方文档：ShaderEffectSource 的 hideSource
    // 「不会阻止鼠标/键盘输入到达 sourceItem」），于是可见梯形与可点矩形分家——
    // 实测列边界差 8/72/161px，点第三列左边会开第二列的项目。
    // 给本层加一个与着色器同源的单应 transform：Qt 的事件分发会先 mapFromScene
    // （含 transform 的逆）再 contains()，命中、悬停、焦点、滚动一起变对。
    // 纹理抓取**不含**源项自身的 transform（实测：抓到的仍是平面 400×300），
    // 所以画面一行不用改；但也因此绝不能关 hideSource，否则内容被画两次。
    Item {
        id: surface
        x: slab.pad
        y: slab.pad
        width: slab.slotW
        height: slab.slotH
        transformOrigin: Item.TopLeft
        transform: Matrix4x4 { matrix: slab.faceMatrix }
    }

    ShaderEffectSource {
        id: cardSource
        sourceItem: surface
        // 去掉源条目的普通绘制，只留下纹理；注意不能再写 visible: false，
        // 那会让纹理抓不到内容（整块板子会消失）。
        hideSource: true
        live: true
        // 同 glassSource：recursive 会让整页一直重绘。
    }

    // 正面内容：顶点着色器把四角摆到投影位置，GPU 按透视正确插值纹理。
    ShaderEffect {
        width: slab.width
        height: slab.height
        property variant source: cardSource
        property vector2d c0: slab.frontQuad[0]
        property vector2d c1: slab.frontQuad[1]
        property vector2d c2: slab.frontQuad[2]
        property vector2d c3: slab.frontQuad[3]
        property vector4d wq: slab.cornerW
        vertexShader: Qt.resolvedUrl("shaders/projective.vert.qsb")
        fragmentShader: Qt.resolvedUrl("shaders/projective.frag.qsb")
        onStatusChanged: if (status === ShaderEffect.Error)
                             console.warn("perspective warp shader failed:", statusString)
    }
}
