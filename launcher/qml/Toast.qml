// Notifications are centred in the top bar and drop and fade into view.
// The backend sets the message and its duration. Quiet notifications use
// a raised surface for news that needs no action.
import QtQuick

Rectangle {
    id: toast
    objectName: "toast"
    property bool shown
    // Never cover the navigation the player is using; controller notices stay at the bottom.
    required property bool forceBottom
    property bool pinBottom: false  // the shown toast's, kept while it leaves
    readonly property bool atBottom: forceBottom || pinBottom
    readonly property real u: root.u
    readonly property string text: backend.toast
    property real offset: 40 * u
    property bool quiet: false  // the shown toast's, kept while it leaves
    readonly property bool hasVolume: indicator.volume.level !== undefined

    visible: shown && opacity > 0
    required property real leftLimit
    required property real rightLimit
    x: Math.max(leftLimit, Math.min((parent.width - width) / 2, rightLimit - width))
    // Keep the toast clear of the clock and above the title even on two lines.
    y: atBottom ? parent.height - height - 44 * u + offset : 80 * u - height / 2 - offset
    width: hasVolume ? indicator.implicitWidth : Math.min(1040 * u, label.width + 64 * u)
    height: hasVolume ? indicator.implicitHeight : Math.max(64 * u, label.height + 26 * u)
    radius: Math.min(height / 2, 32 * u)
    color: hasVolume ? "transparent" : quiet ? Theme.raised2 : Theme.text
    opacity: 0

    onTextChanged: {
        if (text !== "") {
            indicator.volume = backend.toastVolume
            label.text = hasVolume ? "" : text
            quiet = backend.toastQuiet
            pinBottom = backend.toastBottom
            out.stop()
            if (root.frozen) {
                opacity = 1
                offset = 0
            } else {
                into.restart()
            }
        } else {
            into.stop()
            if (root.frozen || backend.header.restricted || root.screen === "hwbench") {
                label.text = ""
                opacity = 0
                offset = 40 * u
            } else {
                out.restart()
            }
        }
    }

    Connections {
        target: root
        function onFrozenChanged() {
            if (!root.frozen)
                return
            if (into.running) {
                into.stop()
                toast.opacity = 1
                toast.offset = 0
            }
            if (out.running) {
                out.stop()
                toast.opacity = 0
                toast.offset = 40 * toast.u
            }
        }
    }
    Component.onDestruction: {
        if (into.running)
            backend.anim("toast", false)
        if (out.running)
            backend.anim("toast", false)
    }

    VolumeIndicator {
        id: indicator
        u: toast.u
        volume: ({})  // keep the last level through the fade-out
        visible: toast.hasVolume
    }

    FontMetrics {
        id: labelFm
        font: label.font
    }
    // A long one's two lines balanced: not a word left alone on the second.
    Text {
        id: label
        objectName: "toastText"
        visible: !toast.hasVolume
        anchors.centerIn: parent
        width: Theme.balanced(text, Math.min(976 * toast.u, toast.rightLimit - toast.leftLimit - 64 * toast.u), labelFm)
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.Wrap
        maximumLineCount: 2
        elide: Text.ElideRight
        textFormat: Text.PlainText
        color: toast.quiet ? Theme.text : Theme.ground
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 28 * toast.u
    }

    ParallelAnimation {
        id: into
        onRunningChanged: backend.anim("toast", running)
        NumberAnimation { target: toast; property: "opacity"; to: 1; duration: 200; easing.type: Easing.OutCubic }
        NumberAnimation { target: toast; property: "offset"; to: 0; duration: 240; easing.type: Easing.OutCubic }
    }
    ParallelAnimation {
        id: out
        onRunningChanged: backend.anim("toast", running)
        NumberAnimation { target: toast; property: "opacity"; to: 0; duration: 200; easing.type: Easing.InCubic }
        NumberAnimation { target: toast; property: "offset"; to: 40 * toast.u; duration: 240; easing.type: Easing.InCubic }
    }
}
