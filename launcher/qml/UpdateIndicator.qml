import QtQuick

// The installer reports a fraction. During restart and the post-boot
// checks the same ring turns around the Couchmix mark.
Item {
    id: badge
    required property real progress
    readonly property real u: root.u
    readonly property color tint: Theme.light ? "#007a55" : "#ad99ff"
    readonly property color secondary: Theme.light ? "#749aff" : "#64dce0"
    width: 480 * u
    height: 288 * u

    Rectangle {
        anchors.centerIn: orbit
        width: 220 * badge.u
        height: width
        radius: width / 2
        color: Theme.light ? "#ffffff" : Theme.raised
    }

    DownloadRing {
        id: orbit
        objectName: "updateProgress"
        anchors.horizontalCenter: parent.horizontalCenter
        width: 264 * badge.u
        height: width
        progress: badge.progress
        strokeWidth: 10 * badge.u
        ink: badge.tint
        // Leave the GPU to the performance test if it runs on this boot.
        live: !root.frozen && !root.asleep && backend.hwbench.state !== "running"
    }

    Image {
        objectName: "updateMark"
        anchors.centerIn: orbit
        width: 140 * badge.u
        height: 120 * badge.u
        // Only the couch, from the two bundled 584 × 120 wordmarks.
        sourceClipRect: Qt.rect(0, 0, 140, 120)
        source: Theme.light ? "../assets/brand/couchmix-emerald.png" : "../assets/brand/couchmix-lilac.png"
        Accessible.name: "Couchmix"
    }

    component Plus: Icon {
        width: 48 * badge.u
        height: width
        path: Theme.icons.add
        stroke: 3.6
    }

    Plus { x: 18 * badge.u; y: 65 * badge.u; rotation: -14; color: badge.tint }
    Plus { x: 405 * badge.u; y: 153 * badge.u; rotation: 18; color: badge.secondary }
    Rectangle {
        x: 392 * badge.u
        y: 36 * badge.u
        width: 24 * badge.u
        height: width
        radius: width / 2
        color: "transparent"
        border.width: 6 * badge.u
        border.color: badge.tint
    }
    Rectangle {
        x: 69 * badge.u
        y: 203 * badge.u
        width: 16 * badge.u
        height: width
        radius: width / 2
        color: badge.secondary
    }
}
