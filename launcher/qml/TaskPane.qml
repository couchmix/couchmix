import QtQuick

// A compact vertical flow.
Item {
    id: pane
    readonly property real u: root.u
    readonly property real padding: Theme.gutter * u
    property bool centered: false
    default property alias content: stack.data
    anchors.horizontalCenter: parent.horizontalCenter
    y: centered ? (parent.height - height) / 2 : Math.min(228 * u - padding, parent.height - 108 * u - height)
    width: 960 * u + 2 * padding
    height: stack.implicitHeight + 2 * padding

    data: [
        Column {
            id: stack
            x: pane.padding
            y: pane.padding
            width: pane.width - 2 * pane.padding
        }
    ]
}
