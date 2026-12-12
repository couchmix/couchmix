import QtQuick

Canvas {
    id: art
    objectName: "wallpaperArt"
    required property string pattern
    required property var cover
    readonly property bool day: Theme.light
    width: pattern === "cover" ? 320 : 1280
    height: width * 9 / 16
    antialiasing: true
    onDayChanged: requestPaint()
    onPatternChanged: requestPaint()

    // Sample opposite corners of a tiny copy of local artwork, without a
    // full-screen blur pass or a full-size copy of the jacket on the GPU.
    Image {
        id: jacket
        visible: false
        asynchronous: true
        sourceSize: Qt.size(2, 2)
        source: art.cover?.image?.startsWith("file:") ? art.cover.image : ""
        onStatusChanged: art.requestPaint()
    }
    readonly property color first: cover?.bg || "#6898ff"
    readonly property color second: cover?.shapes?.[0]?.color || "#aa90ff"
    onFirstChanged: requestPaint()
    onSecondChanged: requestPaint()

    function lighting(ctx) {
        let a = first, b = second
        if (jacket.status === Image.Ready) {
            ctx.drawImage(jacket, 0, 0, 2, 2)
            const p = ctx.getImageData(0, 0, 2, 2).data
            a = Qt.rgba(p[0] / 255, p[1] / 255, p[2] / 255, 1)
            b = Qt.rgba(p[12] / 255, p[13] / 255, p[14] / 255, 1)
            ctx.clearRect(0, 0, 2, 2)
        }
        ctx.scale(width / 100, width / 100)
        wash(ctx, -2, 2, 52, 44, Qt.alpha(a, .37))
        wash(ctx, 100, 53, 51, 39, Qt.alpha(b, .36))
        wash(ctx, 72, -9, 38, 30, Qt.alpha(b, .19))
    }

    // Coordinates are percentages of the width of the 16:9 design.
    function wash(ctx, x, y, w, h, color) {
        ctx.save()
        ctx.translate(x, y)
        ctx.scale(w, h)
        const g = ctx.createRadialGradient(0, 0, 0, 0, 0, 1)
        g.addColorStop(0, color)
        g.addColorStop(1, Qt.alpha(color, 0))
        ctx.fillStyle = g
        ctx.fillRect(-1, -1, 2, 2)
        ctx.restore()
    }

    function sheet(ctx, x, y, angle) {
        ctx.save()
        ctx.translate(x, y)
        ctx.rotate(angle * Math.PI / 180)
        ctx.scale(42, 31)
        const shade = day ? "#657b9e" : "#020719"
        const shadow = ctx.createRadialGradient(0, 0, .99, 0, 0, 1.065)
        shadow.addColorStop(0, Qt.alpha(shade, day ? .28 : .64))
        shadow.addColorStop(.45, Qt.alpha(shade, day ? .09 : .24))
        shadow.addColorStop(1, Qt.alpha(shade, 0))
        ctx.fillStyle = shadow
        ctx.fillRect(-1.07, -1.07, 2.14, 2.14)
        const edge = day ? "#ffffff" : "#394665"
        const paper = ctx.createLinearGradient(-.20, -1, .18, -.25)
        paper.addColorStop(0, day ? "#ffffff" : "#12192f")
        paper.addColorStop(1, day ? "#e2e9f1" : "#243356")
        ctx.fillStyle = paper
        ctx.beginPath()
        ctx.ellipse(-1, -1, 2, 2)
        ctx.fill()
        ctx.strokeStyle = edge
        ctx.lineWidth = .0026
        ctx.stroke()
        ctx.restore()
    }

    function waves(ctx, tint) {
        wash(ctx, 81, 0, 51, 32, tint)
        wash(ctx, 0, 56, 42, 38, tint)
        // Offset stacks leave the center of the page clear for the library.
        sheet(ctx, 20, 67.75, 17)
        sheet(ctx, 17, 74, 10)
        sheet(ctx, 10, 79.5, 4)
        sheet(ctx, 99, -6.7, 199)
        sheet(ctx, 102, -12.8, 192)
        sheet(ctx, 100, -20.5, 186)
    }

    function dots(ctx, tint) {
        wash(ctx, 50, 28, 65, 37, tint)
        ctx.fillStyle = day ? "#6882a1" : "#8095bc"
        for (let y = .47; y < 56.25; y += .94) {
            for (let x = .47; x < 100; x += .94) {
                const distance = Math.min(Math.hypot(x / 49, (56.25 - y) / 43),
                                          Math.hypot((100 - x) / 52, (y + 5) / 37))
                if (distance >= 1) continue
                ctx.globalAlpha = 1 - distance
                ctx.beginPath()
                ctx.ellipse(x - .11, y - .11, .22, .22)
                ctx.fill()
            }
        }
        ctx.globalAlpha = 1
    }

    onPaint: {
        const ctx = getContext("2d")
        ctx.reset()
        if (pattern === "cover") return lighting(ctx)
        ctx.scale(width / 100, width / 100)
        const tint = day ? "#dce8f4" : "#253858"
        if (pattern === "waves") waves(ctx, tint)
        else if (pattern === "dots") dots(ctx, tint)
    }
}
