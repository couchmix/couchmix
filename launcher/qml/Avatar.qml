import QtQuick

Image {
    id: badge
    objectName: "avatarArt"
    property string art
    property bool focused: false
    height: width

    // Each PNG includes the colored disc and its antialiased edge.
    source: art ? "../assets/avatars/" + art.toLowerCase() + ".png" : ""
    // Leave room for FocusLift without resizing the texture during the pulse.
    sourceSize.width: Math.ceil(width * 1.25)
    mipmap: true

    // Leave a gap so the outline stands out even on similarly colored art.
    Rectangle {
        visible: badge.focused
        anchors.fill: parent
        anchors.margins: -7 * root.u
        radius: width / 2
        antialiasing: true
        color: "transparent"
        border.width: Math.max(2, Math.round(4 * root.u))
        border.color: Theme.accent
    }
}
