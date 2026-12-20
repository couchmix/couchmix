// Crisp vector QR code rendered on a white quiet zone from qr.py's
// {size, modules} matrix. Scannable from across the living room.
import QtQuick

Rectangle {
    id: box
    property var qrData: ({})
    readonly property int count: qrData && qrData.size ? qrData.size : 0
    readonly property var modules: qrData && qrData.modules ? qrData.modules : []
    radius: 0
    color: "#ffffff"
    visible: count > 0

    Canvas {
        id: canvas
        anchors.fill: parent
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()

        Connections {
            target: box
            function onQrDataChanged() { canvas.requestPaint() }
        }

        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            // The backing rectangle supplies the white quiet zone and corners.
            ctx.clearRect(0, 0, width, height)
            const n = box.count
            const mods = box.modules
            if (!n || !mods || mods.length < n * n) return
            // ISO/IEC 18004 requires at least a 4-module quiet zone on all four sides.
            const cell = Math.floor(Math.min(width, height) / (n + 8))
            if (cell <= 0) return
            const offX = Math.floor((width - cell * n) / 2)
            const offY = Math.floor((height - cell * n) / 2)
            ctx.fillStyle = "#111318"
            for (let r = 0; r < n; r++) {
                const rowOff = r * n
                for (let c = 0; c < n; c++) {
                    if (mods[rowOff + c]) {
                        ctx.fillRect(offX + c * cell, offY + r * cell, cell, cell)
                    }
                }
            }
        }
    }
}
