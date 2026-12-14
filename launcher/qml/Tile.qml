// One tile: a game's cover (its own art, or a generated one) with its name
// at the bottom, or the plain Add a game tile with its icon.
// Square, its corners rounded at 8% of its side. Badges show downloads,
// available updates, games needing attention and the suspended game.
// A ring around the download arrow shows progress.
//
// size is the side now (animated by the screen), target the side it's
// heading for: the name and the icon are laid out for target and scaled
// on the way, so a tile that grows lays out no text. The cover is drawn
// once, at side, and scaled.
import QtQuick

Item {
    id: tile
    property real size: target
    property real target: 368 * u
    property real side: target  // the cover's drawn size: the largest it's shown at
    property string kind
    property string name
    property string badge
    property string brief
    property string tone
    property string icon
    property real progress: -2
    property var cover: ({})
    property string coverUrl: cover.url || ""
    property string coverBg: cover.bg || ""
    property string coverTitle: cover.title || ""
    property bool hasArtwork: cover.hasArtwork === true
    property real detailOpacity: 1
    property bool ring: false
    readonly property real u: root.u
    readonly property bool art: kind === "game"
    readonly property real s: size / u  // the side in 1080p pixels
    readonly property real t: target / u
    readonly property real radius: size * 0.08
    readonly property real pad: Math.round(s * 0.075) * u
    readonly property real k: size / target

    width: size
    height: size
    // Home and All games already size the tile on focus entry.
    transform: FocusLift {
        item: tile
        selected: tile.ring
        gain: 0
        pulseGain: root.focusPulseAmount
    }

    TileFrame { selected: tile.ring; corner: tile.radius }

    // The tile's colour, or the cover (which brings its own).
    Rectangle {
        anchors.fill: parent
        visible: !tile.art
        radius: tile.radius
        color: Theme.raised
    }

    Cover {
        id: jacket
        objectName: "tileCover"
        visible: tile.art
        width: tile.side
        height: tile.side
        scale: tile.size / tile.side
        transformOrigin: Item.TopLeft
        source: tile.art ? tile.coverUrl : ""
        hasArtwork: tile.art && tile.hasArtwork
        shadeTitle: tile.name !== ""
        detailOpacity: tile.detailOpacity
    }

    // A plain tile's icon, at its top left: 26% of the side.
    Icon {
        visible: !tile.art
        x: tile.pad
        y: tile.pad
        width: Math.round(tile.t * 0.26) * tile.u
        height: width
        scale: tile.k
        transformOrigin: Item.TopLeft
        path: tile.kind === "all" ? Theme.icons.all : tile.kind === "repo" ? Theme.icons.add : ""
        color: Theme.text
        stroke: 1.6
    }

    // The name, on the bottom row the cover leaves clear: bold, a line
    // 1.1 high whose bottom sits 7% of the side up (24 px at least).
    Text {
        opacity: tile.detailOpacity
        readonly property real px: Math.max(28, Math.round(tile.t * 0.095)) * tile.u
        readonly property real lift: Math.max(24, Math.round(tile.s * 0.07)) * tile.u
        x: tile.pad
        y: tile.size - lift - 0.55 * px * tile.k - height / 2
        width: (tile.size - 2 * tile.pad) / tile.k
        scale: tile.k
        transformOrigin: Item.Left
        elide: Text.ElideRight
        maximumLineCount: 1
        textFormat: Text.PlainText
        text: tile.name
        color: jacket.artworkReady ? "#ffffff" : tile.art ? (tile.coverTitle || Theme.text) : Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: px
        font.letterSpacing: -0.01 * px
    }

    // The badge: on the ground's colour, at the top left.
    Rectangle {
        id: badge
        opacity: tile.detailOpacity
        objectName: "tileBadge"
        readonly property real inset: Math.max(14, Math.round(tile.s * 0.035)) * tile.u
        readonly property bool downloading: tile.progress >= -1
        readonly property color ink: downloading ? Theme.accent : Theme.tone(tile.tone)
        readonly property string words: downloading ? "" : tile.brief
        readonly property bool bare: words === ""
        visible: tile.badge !== ""
        x: inset
        y: inset
        height: 52 * tile.u
        // 14 px, the icon, 10 px, the words, 20 px.
        width: bare ? height : Math.min(tile.size - 2 * inset, badgeText.implicitWidth + 70 * tile.u)
        radius: height / 2
        color: downloading ? Theme.accentInk : Theme.ground
        Accessible.role: downloading ? Accessible.ProgressBar : Accessible.StaticText
        Accessible.name: tile.badge

        Loader {
            anchors.fill: parent
            active: badge.visible && badge.downloading
            sourceComponent: DownloadRing {
                progress: tile.progress
                ink: badge.ink
            }
        }

        Icon {
            x: badge.bare ? (badge.height - width) / 2 : 14 * tile.u
            anchors.verticalCenter: parent.verticalCenter
            width: 26 * tile.u
            height: width
            path: Theme.icons[tile.icon] || ""
            color: badge.ink
            stroke: 2.4
        }
        Text {
            id: badgeText
            x: 50 * tile.u
            anchors.verticalCenter: parent.verticalCenter
            width: badge.width - 70 * tile.u
            elide: Text.ElideRight
            visible: !badge.bare
            textFormat: Text.PlainText
            text: badge.words
            color: badge.ink
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * tile.u
        }
    }
}
