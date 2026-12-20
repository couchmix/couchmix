// A game that's slow to start: on the ground, the game's tile (its cover
// and name, 400 px), "Starting <name>..." under it and a bar whose block
// sweeps, the download bar's colours. Most games are in front within a
// second on the Pi, which this waits out (console.py, LAUNCH_SHOW_S); a
// slow one takes 9 s. It stays until the game's first frame, the game's
// window held below ours, and goes with a clear frame before the
// supervisor raises the game: the frame left here is what a later Home
// raises (backend.py). Without that hold, it goes when the runner says it
// has loaded the game.
import QtQuick

Item {
    id: launching
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.launch
    readonly property bool measured: (info.progress ?? -1) >= 0
    readonly property bool art: info.cover !== undefined && info.cover.bg !== undefined

    visible: shown

    Column {
        id: launchContent
        anchors.horizontalCenter: parent.horizontalCenter
        // Keep the cover and progress bar stationary when the slow-start note arrives.
        y: (launching.height - track.y - track.height) / 2
        width: Math.min(960 * launching.u, Math.max(track.width, title.implicitWidth, note.implicitWidth, skipHint.implicitWidth))

        Tile {
            objectName: "launchCover"
            visible: launching.art
            anchors.horizontalCenter: parent.horizontalCenter
            kind: "game"
            name: launching.info.name || ""
            cover: launching.info.cover || {}
            target: 400 * launching.u
        }

        Item { width: 1; height: 56 * launching.u; visible: launching.art }

        Text {
            id: title
            objectName: "launchTitle"
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: launching.info.title || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 40 * launching.u
            font.letterSpacing: -0.4 * launching.u
        }

        Item { width: 1; height: 36 * launching.u }

        // Normal startup has no total. A runtime download reports bytes.
        Rectangle {
            id: track
            anchors.horizontalCenter: parent.horizontalCenter
            width: 400 * launching.u
            height: 12 * launching.u
            radius: height / 2
            color: Theme.raised2
            clip: true

            Rectangle {
                visible: launching.measured
                width: track.width * (launching.info.progress ?? 0)
                height: track.height
                radius: track.radius
                color: Theme.text
            }

            Rectangle {
                id: sweep
                visible: !launching.measured
                width: track.width / 4
                height: track.height
                radius: track.radius
                color: Theme.text
            }

            SequentialAnimation {
                running: launching.shown && !launching.measured && !root.frozen
                loops: Animation.Infinite
                onRunningChanged: backend.anim("progress", running)
                XAnimator { target: sweep; from: 0; to: track.width - sweep.width; duration: 900; easing.type: Easing.InOutSine }
                XAnimator { target: sweep; from: track.width - sweep.width; to: 0; duration: 900; easing.type: Easing.InOutSine }
            }
        }

        Item { width: 1; height: 36 * launching.u; visible: note.visible }

        // Some games take a while: said from LAUNCH_SLOW_S.
        Text {
            id: note
            objectName: "launchNote"
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            textFormat: Text.PlainText
            visible: text !== ""
            text: launching.info.note || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 30 * launching.u
        }

        Item { width: 1; height: 20 * launching.u; visible: skipHint.visible }

        Text {
            id: skipHint
            objectName: "launchSkipHint"
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            textFormat: Text.PlainText
            visible: text !== ""
            text: launching.info.skip_hint || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 22 * launching.u
        }
    }

}
