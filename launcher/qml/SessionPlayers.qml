// Each controller has its own cursor. Matching colors and player numbers
// connect the controller strip to the rings, even on a shared Guest tile.
import QtQuick

Item {
    id: picker
    objectName: "sessionPlayers"
    readonly property var info: backend.sessionPlayers
    readonly property bool overlay: info.mode === "overlay"
    readonly property bool launch: info.mode === "launch"
    readonly property var cards: info.cards || []
    readonly property var pads: info.slots || []
    readonly property real u: root.u
    readonly property int cols: info.columns || 1
    readonly property int rows: Math.ceil(cards.length / cols)
    readonly property real side: (rows > 1 ? 134 : 178) * u
    readonly property var colors: Theme.light
        ? ["#165ec3", "#bd3834", "#138056", "#8642b9"]
        : ["#65b2ff", "#ff8273", "#61de9e", "#ca9aff"]

    // Start the entry fade explicitly. A Behavior enabled by visible
    // can miss the first frame when Gate opens and both change together.
    readonly property bool fading: info.fading === true
    readonly property bool live: visible && !root.frozen && !root.asleep
    visible: root.screens && root.screen === "session_players"
    onLiveChanged: {
        fade.stop()
        opacity = 0
        if (live && !fading)
            fade.start()
    }
    onFadingChanged: if (live) fade.restart()
    NumberAnimation {
        id: fade
        target: picker
        property: "opacity"
        to: picker.fading ? 0 : 1
        duration: picker.info.fadeMs || Theme.fade
        easing.type: Easing.OutCubic
        onRunningChanged: backend.anim("screen", running)
    }

    component Label: Text {
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 28 * picker.u
        horizontalAlignment: Text.AlignHCenter
    }
    component Badge: Rectangle {
        required property int slot
        property bool locked: false
        // At Home any spare can take the next slot. Its color identifies
        // the cursor until the player number is known.
        readonly property bool unassigned: picker.info.mode === "home" && picker.pads.length > 1 && !locked
        color: picker.colors[slot]
        width: (locked ? 74 : 52) * picker.u
        height: 38 * picker.u
        radius: height / 2
        border.color: Theme.ground
        border.width: 2 * picker.u
        Label {
            id: number
            visible: !parent.unassigned
            anchors.centerIn: parent
            text: "P" + (parent.slot + 1) + (parent.locked ? " ✓" : "")
            color: Theme.light ? "white" : "#0c1221"
            font.pixelSize: 22 * picker.u
            font.weight: Theme.bold
        }
        Icon {
            visible: parent.unassigned
            anchors.centerIn: parent
            width: 28 * picker.u
            height: width
            color: number.color
            path: Theme.icons.pad
        }
    }

    Rectangle {
        objectName: "sessionScrim"
        visible: picker.overlay
        anchors.fill: parent
        color: "#8c000000"
    }
    ModalPanel {
        objectName: "sessionPanel"
        visible: picker.overlay
        anchors.centerIn: parent
        width: Math.max(1170 * picker.u, board.width + 96 * picker.u)
        height: board.height + 104 * picker.u
    }
    Column {
        id: board
        objectName: "sessionBoard"
        anchors.centerIn: parent
        anchors.verticalCenterOffset: picker.overlay ? 0 : 50 * picker.u
        spacing: (picker.rows > 1 ? 18 : 34) * picker.u
        width: Math.max(1130, picker.cols * 262) * picker.u

        Label {
            objectName: "sessionTitle"
            width: parent.width
            text: "Who’s playing?"
            font.pixelSize: (picker.overlay ? 52 : 60) * picker.u
            font.weight: Theme.bold
        }
        Label {
            objectName: "sessionDisclosure"
            width: parent.width
            color: Theme.muted
            text: picker.info.disclosure || ""
            visible: text !== ""
            wrapMode: Text.Wrap
            font.pixelSize: 25 * picker.u
        }

        Item {
            width: parent.width
            readonly property real step: picker.side + 114 * picker.u
            height: picker.rows * step
            Repeater {
                model: picker.cards.length
                delegate: Item {
                    id: card
                    required property int index
                    readonly property var person: picker.cards[index] || ({})
                    readonly property var badges: person.badges || []
                    readonly property int row: Math.floor(index / picker.cols)
                    readonly property int rowCount: Math.min(picker.cols, picker.cards.length - row * picker.cols)
                    objectName: "sessionTile"
                    width: 262 * picker.u
                    height: parent.step
                    x: (parent.width - rowCount * width) / 2 + (index % picker.cols) * width
                    y: row * parent.step + 16 * picker.u

                    Item {
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: picker.side
                        height: width
                        Avatar {
                            anchors.fill: parent
                            art: card.person.art || ""
                        }
                        Rectangle {
                            anchors.fill: parent
                            radius: width / 2
                            color: Theme.raised2
                            visible: !card.person.art
                            Icon {
                                width: parent.width * 0.6
                                height: width
                                anchors.centerIn: parent
                                color: Theme.text
                                path: Theme.icons.pad
                                stroke: 1.7
                            }
                        }

                        Repeater {
                            model: card.badges
                            delegate: Rectangle {
                                required property var modelData
                                required property int index
                                anchors.fill: parent
                                anchors.margins: -(9 + 6 * index) * picker.u
                                color: "transparent"
                                radius: width / 2
                                border.width: Math.max(2, 4 * picker.u)
                                border.color: picker.colors[modelData.slot]
                                antialiasing: true
                            }
                        }
                        Row {
                            anchors.horizontalCenter: parent.horizontalCenter
                            y: picker.side - 14 * picker.u
                            Repeater {
                                model: card.badges
                                delegate: Badge {
                                    required property var modelData
                                    objectName: "sessionCursor"
                                    slot: modelData.slot
                                    locked: modelData.locked
                                }
                            }
                        }
                    }
                    Label {
                        objectName: "sessionName"
                        width: parent.width - 16 * picker.u
                        anchors.horizontalCenter: parent.horizontalCenter
                        y: picker.side + 40 * picker.u
                        text: card.person.name || ""
                        color: card.badges.length ? Theme.text : Theme.muted
                        elide: Text.ElideRight
                        font.pixelSize: 30 * picker.u
                    }
                }
            }
        }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 10 * picker.u
            Repeater {
                model: picker.pads
                delegate: Badge {
                    required property int modelData
                    slot: modelData
                }
            }
            Label {
                anchors.verticalCenter: parent.verticalCenter
                leftPadding: 8 * picker.u
                text: (picker.info.count ? picker.info.count + " / " : "Up to ")
                      + (picker.info.capacity || 0) + " players"
                font.pixelSize: 26 * picker.u
            }
            Label {
                anchors.verticalCenter: parent.verticalCenter
                visible: text !== ""
                leftPadding: 24 * picker.u
                text: picker.info.hint || ""
                color: Theme.muted
                font.pixelSize: 26 * picker.u
            }
        }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 44 * picker.u
            Label {
                anchors.verticalCenter: parent.verticalCenter
                text: picker.info.controls || ""
            }
            Rectangle {
                visible: picker.launch && picker.pads.length > 1
                objectName: "sessionStart"
                width: 240 * picker.u
                height: 72 * picker.u
                radius: height / 2
                color: picker.info.ready ? Theme.accent : Theme.raised2
                Label {
                    anchors.centerIn: parent
                    color: picker.info.ready ? Theme.accentInk : picker.info.count ? Theme.text : Theme.muted
                    text: picker.info.start || ""
                }
            }
        }
    }
}
