// A stroke icon: a 24 by 24 SVG path, round caps and joins, scaled to the
// item. Served by IconImageProvider and shared in Qt Quick's pixmap cache so
// repeated rows, keys and tiles reuse one texture with no per-icon Canvas.
import QtQuick

Image {
    id: icon
    property string path
    property color color: Theme.text
    property real stroke: 2  // in the path's 24ths

    readonly property int pxW: Math.max(0, Math.round(width))
    readonly property int pxH: Math.max(0, Math.round(height))
    source: visible && path !== "" && pxW > 0 && pxH > 0
            ? "image://icon/" + encodeURIComponent(color.toString()) + "/" + stroke + "/" + encodeURIComponent(path)
            : ""
    sourceSize: Qt.size(pxW, pxH)
    asynchronous: false
    cache: true
    smooth: true
}
