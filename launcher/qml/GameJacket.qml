import QtQuick

// On GitHub games the cover and its scan strip form one jacket. A generated
// cover carries its ink and paper into the strip. Never tint the game's art.
Item {
    id: jacket
    required property var info
    readonly property var cover: info.cover || ({})
    readonly property bool hasCode: (info.qr || {}).size > 0
    readonly property color ink: cover.title || Theme.text
    readonly property real u: root.u
    readonly property real corner: width * .08
    readonly property real artHeight: info.details ? art.paintedHeight : width
    height: artHeight + (hasCode ? 224 * u : 0)

    Item {
        anchors.centerIn: parent
        width: jacket.hasCode ? jacket.width : art.paintedWidth
        height: jacket.hasCode ? jacket.height : art.paintedHeight
        TileFrame { selected: false; corner: parent.width * .08 }
    }
    Rectangle {
        anchors.fill: parent
        visible: jacket.hasCode
        color: jacket.cover.bg || Theme.raised
        radius: jacket.corner
    }
    Cover {
        id: art
        objectName: "pageCover"
        y: (jacket.artHeight - height) / 2
        width: jacket.width
        height: width
        artOnly: !jacket.info.details
        source: jacket.cover.url || ""
        hasArtwork: jacket.cover.hasArtwork === true
    }
    Item {
        id: strip
        y: jacket.artHeight
        width: jacket.width
        height: jacket.height - y
        visible: jacket.hasCode

        Row {
            x: 32 * jacket.u
            spacing: 10 * jacket.u
            Repeater {
                model: jacket.hasCode ? 23 : 0
                Rectangle {
                    width: 13.7 * jacket.u
                    height: 3 * jacket.u
                    radius: height / 2
                    color: Qt.alpha(jacket.ink, 0.36)
                }
            }
        }
        QrCode {
            id: repoQr
            objectName: "repoQr"
            anchors.right: parent.right
            anchors.rightMargin: 26 * jacket.u
            anchors.verticalCenter: parent.verticalCenter
            width: 176 * jacket.u
            height: width
            radius: 18 * jacket.u
            qrData: jacket.info.qr || ({})
            visible: jacket.hasCode && backend.dialog.kind !== "support" && backend.dialog.kind !== "itch"
        }
    }
    Column {
        visible: jacket.info.details === true
        x: jacket.hasCode ? 36 * jacket.u : 0
        y: strip.y + (jacket.hasCode ? (strip.height - height) / 2 : 30 * jacket.u)
        width: jacket.hasCode ? repoQr.x - x - 24 * jacket.u : jacket.width
        spacing: 8 * jacket.u
        Text {
            visible: jacket.hasCode
            textFormat: Text.PlainText
            text: "View on GitHub"
            color: jacket.ink
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 34 * jacket.u
        }
        Text {
            objectName: "pageSubtitle"
            width: parent.width
            textFormat: Text.PlainText
            text: jacket.info.subtitle || ""
            wrapMode: Text.Wrap
            elide: Text.ElideRight
            maximumLineCount: 3
            color: jacket.hasCode ? jacket.ink : Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * jacket.u
        }
    }
}
