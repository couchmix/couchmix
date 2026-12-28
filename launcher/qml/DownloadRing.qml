import QtQuick

Canvas {
    id: ring
    required property real progress
    required property color ink
    property real strokeWidth: width * 0.08
    property bool live: root.live
    property real phase: 0
    rotation: progress < 0 ? phase : 0
    antialiasing: true
    onProgressChanged: requestPaint()
    onInkChanged: requestPaint()
    onStrokeWidthChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()

    NumberAnimation on phase {
        running: ring.progress < 0 && ring.visible && ring.live
        loops: Animation.Infinite
        from: 0
        to: 360
        duration: 1200
        onRunningChanged: backend.anim("progress", running)
        Component.onDestruction: if (running) backend.anim("progress", false)
    }

    onPaint: {
        const ctx = getContext("2d")
        ctx.reset()
        if (width <= 0 || height <= 0) return
        const center = width / 2
        const radius = center - strokeWidth
        const start = -Math.PI / 2
        const turn = 2 * Math.PI
        ctx.lineWidth = strokeWidth
        ctx.lineCap = "round"
        ctx.strokeStyle = Qt.alpha(ink, 0.25)
        ctx.beginPath()
        ctx.arc(center, center, radius, 0, turn)
        ctx.stroke()
        const fraction = progress < 0 ? 0.25 : Math.min(1, progress)
        if (fraction > 0) {
            ctx.strokeStyle = ink
            ctx.beginPath()
            ctx.arc(center, center, radius, start, start + turn * fraction)
            ctx.stroke()
        }
    }
}
