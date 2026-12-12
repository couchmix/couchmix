import QtQuick

// A gap the color of the page separates focus from even a matching cover.
Rectangle {
    required property real corner
    readonly property real outset: 10 * root.u
    anchors.fill: parent
    anchors.margins: -outset
    radius: corner + outset
    color: "transparent"
    border.width: Math.max(2, Math.round(6 * root.u))
    border.color: Theme.accent
}
