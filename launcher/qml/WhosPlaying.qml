// Who's playing? At boot and when the screen wakes from off, unless there's
// nothing to ask (ask_who). The title as the pairing screen's (64 px,
// centred), then every profile's avatar and Guest in a row across the middle,
// each with its name under it. The one playing last has the focus: the artwork
// grows and gains an outline like a focused tile, so one A carries on.
import QtQuick

Fader {
    id: who

    readonly property real u: root.u
    readonly property var info: backend.whos
    readonly property var people: info.profiles || []
    readonly property int sel: info.focus || 0
    readonly property real rowGap: 64 * u
    readonly property real gap: 40 * u
    // Up to six at full size; all nine fit the 1680 px between the margins.
    readonly property real cell: Math.min(232 * u, (1680 * u - (people.length - 1) * gap) / Math.max(1, people.length))
    readonly property real side: Math.min(176 * u, cell - 40 * u)

    Text {
        id: heading
        objectName: "whosTitle"
        anchors.horizontalCenter: parent.horizontalCenter
        y: (who.height - height - who.rowGap - players.height) / 2
        textFormat: Text.PlainText
        text: who.info.title || ""
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 64 * who.u
        font.letterSpacing: -0.64 * who.u
    }

    Row {
        id: players
        objectName: "whosRow"
        anchors.horizontalCenter: parent.horizontalCenter
        y: heading.y + heading.height + who.rowGap
        spacing: who.gap

        Repeater {
            model: who.people
            delegate: Item {
                id: person
                required property int index
                required property var modelData
                readonly property bool focused: index === who.sel
                objectName: "whosProfile"
                width: who.cell
                height: name.y + name.height

                Item {
                    id: disc
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: who.side
                    height: who.side
                    transform: FocusLift { item: disc; selected: person.focused; gain: 0.16; animate: who.active && root.live }

                    Avatar {
                        anchors.fill: parent
                        art: person.modelData.art || ""
                        guest: person.modelData.guest === true
                        focused: person.focused
                    }
                }
                Text {
                    id: name
                    objectName: "whosName"
                    anchors.horizontalCenter: parent.horizontalCenter
                    y: who.side + 44 * who.u
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: person.modelData.name || ""
                    color: person.focused ? Theme.text : Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 32 * who.u
                }
            }
        }
    }
}
