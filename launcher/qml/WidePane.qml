import QtQuick

// A full-width work surface. Bounds refer to content in page coordinates.
Item {
    readonly property real u: root.u
    readonly property real padding: Theme.gutter * u

    readonly property real contentInset: root.pageMargin
    property real contentTop: 160 * u
    required property real contentBottom

    readonly property real availableContentHeight: parent.height - 120 * u - contentTop - padding

    x: contentInset - padding
    y: contentTop - padding
    width: parent.width - 2 * x
    height: contentBottom - contentTop + 2 * padding
}
