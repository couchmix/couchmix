import QtQuick

// The three first-use actions each occupy two cover slots.
Rectangle {
    id: card
    required property string kind
    required property string title
    required property bool selected
    readonly property real u: root.u
    readonly property bool search: kind === "search"
    readonly property bool repo: kind === "repo"
    readonly property color ink: search ? "#ffffff" : "#0a0a0c"

    objectName: "startCard"
    Accessible.role: Accessible.Button
    Accessible.name: title
    radius: 22 * u
    color: search ? "#1d5bff" : repo ? "#13b872" : "#ff5596"
    transform: FocusLift {
        item: card
        selected: card.selected
        gain: 0.025
        pulseGain: Math.min(root.focusPulseAmount, 0.014)
    }
    FocusOutline { visible: card.selected; corner: card.radius }

    // The site's scanlines and dots belong to the cards. Paint them once
    // at rest so the focus animation only scales the finished texture.
    Canvas {
        anchors.fill: parent
        visible: !card.search
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            if (!visible || !width || !height || !card.u) return
            ctx.beginPath()
            ctx.roundedRect(0, 0, width, height, card.radius, card.radius)
            ctx.clip()
            if (card.repo) {
                const wash = ctx.createLinearGradient(0, 0, width, height * 0.55)
                wash.addColorStop(0.45, "#13b872")
                wash.addColorStop(1, "#46c78b")
                ctx.fillStyle = wash
                ctx.fillRect(0, 0, width, height)
                ctx.fillStyle = "rgba(0,74,61,0.06)"
                for (let y = 0; y < height; y += 7 * card.u)
                    ctx.fillRect(0, y, width, card.u)
            } else {
                ctx.fillStyle = "rgba(162,20,76,0.22)"
                const step = 16 * card.u
                ctx.beginPath()
                for (let y = step / 2; y < height; y += step)
                    for (let x = step / 2; x < width; x += step)
                        ctx.ellipse(x, y, 3 * card.u, 3 * card.u)
                ctx.fill()
            }
        }
    }

    Image {
        objectName: "startArt"
        anchors.horizontalCenter: parent.horizontalCenter
        y: (card.repo ? 39 : 12) * card.u
        width: card.width - 48 * card.u
        height: (card.repo ? 106 : 160) * card.u
        source: "../assets/brand/" + (card.search ? "controllers" : card.repo ? "github" : "developer-laptop") + ".png"
        fillMode: Image.PreserveAspectFit
        smooth: true
    }

    Text {
        x: 28 * card.u
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 20 * card.u
        text: card.title
        textFormat: Text.PlainText
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 38 * card.u
        font.letterSpacing: -1.1 * card.u
        color: card.ink
    }
    Icon {
        anchors.right: parent.right
        anchors.rightMargin: 28 * card.u
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 22 * card.u
        width: 36 * card.u
        height: width
        path: "M4 12h16M14 6l6 6-6 6"
        stroke: 2.4
        color: card.ink
    }
}
