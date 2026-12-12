import QtQuick

// Only overlays need a separate surface. Pages sit directly on the ground.
Rectangle {
    readonly property real u: root.u
    readonly property real padding: Theme.gutter * u
    color: Theme.ground
    radius: 26 * u
    border.color: Theme.raised2
    border.width: Math.max(1, 2 * u)
}
