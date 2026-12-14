// A cached, rounded jacket with room for the title over the artwork.
// Procedural covers rasterize once via CoverImageProvider and stay in Qt's
// texture cache; local artwork decodes off-thread in CoverLoader and swaps in
// synchronously once ready.
import QtQuick

Item {
    id: jacket
    property string source: ""
    property bool hasArtwork: false
    property bool shadeTitle: false
    property real detailOpacity: 1
    property int coverTick: 0
    // Quantize raster size so Home (258), Library (266) and Game info (200)
    // share one cached texture per game at 1080p and 720p.
    readonly property int rasterSide: width <= 0 ? 0
        : width <= 266 ? 266
        : width <= 400 ? 400
        : Math.ceil(width / 64) * 64
    readonly property string resolvedSource: {
        const _ = coverTick
        if (source === "" || rasterSide <= 0)
            return ""
        return backend.coverSource(source, rasterSide)
    }
    readonly property bool artworkReady: hasArtwork && resolvedSource === source && img.status === Image.Ready

    Connections {
        target: backend
        enabled: jacket.hasArtwork && jacket.resolvedSource !== jacket.source
        function onCoverLoaded() { jacket.coverTick++ }
    }

    Image {
        id: img
        anchors.fill: parent
        source: jacket.resolvedSource
        sourceSize: jacket.rasterSide > 0 ? Qt.size(jacket.rasterSide, jacket.rasterSide) : Qt.size(0, 0)
        asynchronous: false
        cache: true
        smooth: true
        fillMode: Image.Stretch
        visible: jacket.resolvedSource !== ""
    }

    // Fading detailOpacity during shelf scroll only updates a GPU uniform
    // instead of repainting and re-uploading cover canvases every frame.
    Rectangle {
        anchors.fill: parent
        radius: width * 0.08
        visible: jacket.artworkReady && jacket.shadeTitle && jacket.detailOpacity > 0
        opacity: jacket.detailOpacity
        gradient: Gradient {
            GradientStop { position: 0.00; color: "#00101118" }
            GradientStop { position: 0.48; color: "#00101118" }
            GradientStop { position: 0.83; color: "#ad101118" }
            GradientStop { position: 1.00; color: "#f2101118" }
        }
    }
}
