// A cached, rounded jacket with room for the title over the artwork.
import QtQuick

Canvas {
    property var spec: ({})
    property bool shadeTitle: false
    property bool hasArtwork: false
    property real detailOpacity: 1
    readonly property url texture: spec && spec.image && spec.image.startsWith("file:") ? spec.image : ""
    property url loadedTexture
    property string specKey: ""
    antialiasing: true

    onTextureChanged: {
        if (loadedTexture.toString()) unloadImage(loadedTexture)
        hasArtwork = false
        loadedTexture = texture
        if (texture.toString()) {
            loadImage(texture)
            hasArtwork = isImageLoaded(texture)
        }
        requestPaint()
    }
    onImageLoaded: {
        hasArtwork = texture.toString() !== "" && isImageLoaded(texture)
        requestPaint()
    }
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()
    onSpecChanged: {
        const next = JSON.stringify(spec || {})
        if (next === specKey)
            return
        specKey = next
        requestPaint()
    }
    onShadeTitleChanged: requestPaint()
    onDetailOpacityChanged: requestPaint()

    function drawShape(ctx, shape) {
        ctx.save()
        ctx.translate(shape.x, shape.y)
        if (shape.clip) {
            ctx.beginPath()
            ctx.rect(0, 0, shape.w, shape.h)
            ctx.clip()
        }
        ctx.translate(shape.rx + shape.rw / 2, shape.ry + shape.rh / 2)
        if (shape.rot) ctx.rotate(shape.rot * Math.PI / 180)
        const inset = shape.border / 2
        ctx.beginPath()
        ctx.roundedRect(-shape.rw / 2 + inset, -shape.rh / 2 + inset,
                        shape.rw - 2 * inset, shape.rh - 2 * inset,
                        Math.max(0, shape.radius - inset), Math.max(0, shape.radius - inset))
        if (shape.fill) {
            ctx.fillStyle = shape.color
            ctx.fill()
        } else {
            ctx.strokeStyle = shape.color
            ctx.lineWidth = shape.border
            ctx.stroke()
        }
        ctx.restore()
    }

    onPaint: {
        const ctx = getContext("2d")
        ctx.reset()
        if (!width || !height) return
        // Every jacket supplies its own background, independent of appearance.
        ctx.fillStyle = spec.bg || "transparent"
        ctx.fillRect(0, 0, width, height)
        const image = texture.toString() && isImageLoaded(texture) ? texture : ""
        if (image) {
            ctx.drawImage(image, 0, 0, width, height)
        } else {
            ctx.save()
            ctx.scale(width / 400, height / 400)
            for (const shape of spec.shapes || []) drawShape(ctx, shape)
            ctx.restore()
        }
        ctx.globalAlpha = detailOpacity
        if (image && shadeTitle && detailOpacity > 0) {
            const shade = ctx.createLinearGradient(0, 0, 0, height)
            shade.addColorStop(.48, "rgba(16,17,24,0)")
            shade.addColorStop(.83, "rgba(16,17,24,0.68)")
            shade.addColorStop(1, "rgba(16,17,24,0.95)")
            ctx.fillStyle = shade
            ctx.fillRect(0, 0, width, height)
        }
        ctx.globalAlpha = 1
        // A motif can set its own rectangular clip. Cut the jacket after
        // composing all its layers so those clips cannot expose a corner.
        ctx.beginPath()
        // Extend past fractional canvas bounds to erase every outer-edge sample.
        ctx.rect(-2, -2, width + 4, height + 4)
        ctx.roundedRect(0, 0, width, height, width * .08, height * .08)
        ctx.fillRule = Qt.OddEvenFill
        ctx.globalCompositeOperation = "destination-out"
        ctx.fillStyle = "black"
        ctx.fill()
    }
}
