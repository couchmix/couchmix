// The same bar on the launcher and above a game.
import QtQuick

Rectangle {
    id: indicator
    required property real u
    required property var volume
    implicitWidth: Math.round(480 * u)
    implicitHeight: Math.round(64 * u)
    radius: height / 2
    color: Theme.raised2
    Accessible.role: Accessible.ProgressBar
    Accessible.name: volume.text || ""

    Text {
        objectName: "volumeLabel"
        anchors.left: parent.left
        anchors.right: track.left
        anchors.verticalCenter: parent.verticalCenter
        horizontalAlignment: Text.AlignHCenter
        text: "Volume"
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: Math.round(28 * indicator.u)
    }

    Rectangle {
        id: track
        objectName: "volumeTrack"
        anchors.right: parent.right
        anchors.rightMargin: Math.round(28 * indicator.u)
        anchors.verticalCenter: parent.verticalCenter
        width: Math.round(300 * indicator.u)
        height: Math.round(12 * indicator.u)
        radius: height / 2
        color: Qt.alpha(Theme.text, 0.22)

        Rectangle {
            objectName: "volumeFill"
            width: parent.width * (indicator.volume.level || 0)
            height: parent.height
            radius: parent.radius
            color: Theme.text
        }
    }
}
