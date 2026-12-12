import QtQuick

// Keep the shadow and focus outline behind both jackets and first-use cards.
Item {
    id: frame
    required property bool selected
    required property real corner
    readonly property real outset: selected ? 10 * root.u : 0
    z: -1
    anchors.fill: parent
    anchors.margins: -outset

    // Feather the edges without a per-tile blur or an offscreen texture.
    component Shadow: Rectangle {
        required property real spread
        anchors.centerIn: parent
        anchors.verticalCenterOffset: (frame.selected ? 9 : 5) * root.u
        width: parent.width + 2 * spread * root.u
        height: parent.height + 2 * spread * root.u
        radius: frame.corner + frame.outset + spread * root.u
        color: Theme.light ? "#243659" : "#01030d"
    }
    Shadow { spread: 9; opacity: Theme.light ? .018 : .05 }
    Shadow { spread: 6; opacity: Theme.light ? .025 : .08 }
    Shadow { spread: 3; opacity: Theme.light ? .037 : .12 }
    Shadow { spread: 0; opacity: Theme.light ? .065 : .18 }

    // Match the picker panel. Draw just outside the art so it stays intact.
    Rectangle {
        anchors.fill: parent
        anchors.margins: frame.outset - border.width
        radius: frame.corner + border.width
        color: "transparent"
        border.color: Theme.raised2
        border.width: Math.max(1, Math.round(2 * root.u))
    }

    // A gap separates focus from even a matching cover.
    Rectangle {
        visible: frame.selected
        anchors.fill: parent
        radius: frame.corner + frame.outset
        color: "transparent"
        border.width: Math.max(2, Math.round(6 * root.u))
        border.color: Theme.accent
    }
}
