import QtQuick
import Vocalis 1.0

Item {
    id: space
    property color ink: Shell.theme.accent
    property real retreat: 1
    property bool surfaceWash: false
    property bool projectPlane: false
    property color paper: Shell.theme.surface
    onPaperChanged: orbit.requestPaint()
    clip: true
    Accessible.ignored: true

    Canvas {
        id: orbit
        width: parent.width
        height: parent.height
        opacity: space.surfaceWash ? 1 : 0.66
        transform: Translate {
            x: (1 - space.retreat) * 12
            y: (1 - space.retreat) * 9
        }
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        Connections { target: space; function onInkChanged() { orbit.requestPaint() } }
        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            const widthUnits = space.projectPlane ? 800 : 880
            const heightUnits = space.projectPlane ? 270 : 240
            const scale = Math.max(width / widthUnits, height / heightUnits)
            if (!(scale > 0)) return
            if (space.surfaceWash) {
                const wash = ctx.createRadialGradient(width * 0.91, height * 0.06, 0,
                                                      width * 0.91, height * 0.06, width * 0.60)
                wash.addColorStop(0, Qt.tint(space.paper, Qt.rgba(space.ink.r, space.ink.g, space.ink.b,
                                                                  space.projectPlane ? 0.15 : 0.07)))
                wash.addColorStop(1, space.paper)
                ctx.fillStyle = wash
                ctx.fillRect(0, 0, width, height)
            }
            ctx.translate((width - widthUnits * scale) / 2, (height - heightUnits * scale) / 2)
            ctx.scale(scale, scale)
            ctx.strokeStyle = space.ink
            ctx.fillStyle = space.ink
            ctx.lineWidth = 1
            ctx.globalAlpha = space.projectPlane ? 0.25 : 0.26
            ctx.save()
            ctx.translate(space.projectPlane ? 665 : 645, space.projectPlane ? 103 : 124)
            ctx.rotate(-14 * Math.PI / 180)
            const rings = space.projectPlane ? [[245, 76]] : [[260, 65], [282, 84]]
            for (const radii of rings) {
                ctx.beginPath()
                ctx.ellipse(-radii[0], -radii[1], radii[0] * 2, radii[1] * 2)
                ctx.stroke()
            }
            ctx.restore()
            ctx.beginPath()
            ctx.moveTo(0, 139)
            if (space.projectPlane) {
                ctx.lineTo(800, 139)
                ctx.moveTo(640, 0); ctx.lineTo(640, 270)
            } else {
                ctx.lineTo(880, 139)
            }
            ctx.stroke()
            if (!space.projectPlane) {
                ctx.beginPath(); ctx.arc(726, 43, 4, 0, Math.PI * 2); ctx.fill()
            }
        }
    }
}
