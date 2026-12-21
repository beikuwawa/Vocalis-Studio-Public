import QtQuick

// Crop inside the rounded image itself, including with the software renderer.
Canvas {
    id: frame
    required property var person
    property bool detail: false
    property real corner: 15
    property bool roundRight: true
    readonly property url photo: "qrc:/assets/credits/" + person.avatar
    property bool ready: false
    readonly property bool contain: (detail ? person.detailFit : person.avatarFit) === "contain"
    antialiasing: true
    smooth: true
    Component.onCompleted: {
        // A detail image already cached by the tile completes without imageLoaded.
        loadImage(photo)
        ready = isImageLoaded(photo)
    }
    onImageLoaded: {
        ready = isImageLoaded(photo)
        requestPaint()
    }
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()
    onCornerChanged: requestPaint()
    onRoundRightChanged: requestPaint()
    onPaint: {
        const ctx = getContext("2d")
        ctx.clearRect(0, 0, width, height)
        if (!ready || width <= 0 || height <= 0) return
        const rw = roundRight ? corner : 0
        ctx.save()
        ctx.beginPath()
        ctx.moveTo(0, height)
        ctx.lineTo(0, corner)
        ctx.arcTo(0, 0, corner, 0, corner)
        ctx.lineTo(width - rw, 0)
        if (rw > 0) ctx.arcTo(width, 0, width, rw, rw)
        ctx.lineTo(width, height)
        ctx.closePath()
        ctx.clip()
        ctx.fillStyle = person.id === "chatgpt" ? "#eee5fb"
                      : person.id === "red" && detail ? "#fafafa" : "#ffffff"
        ctx.fillRect(0, 0, width, height)
        const boxH = detail && person.id === "red" ? height * 0.96 : height
        const fitted = contain ? Math.min(width, boxH * person.aspect) : Math.max(width, boxH * person.aspect)
        const w = fitted * (detail ? 1 : person.avatarZoom)
        const h = w / person.aspect
        const pos = (detail ? person.detailPositionY : person.thumbnailPositionY) / 100
        ctx.drawImage(photo, (width - w) / 2, (boxH - h) * pos, w, h)
        ctx.restore()
    }
}
