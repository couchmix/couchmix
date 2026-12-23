// Change player order, from Settings > Controllers: A on
// each controller in the order wanted, and each pad's player number and
// LEDs follow at once. Laid out as the pairing screen (Pairing.qml,
// "Connect a controller"): centred, 960 px wide,
// the title, what to do, the pads on one raised panel (104 px rows; 80 px
// from three on), then Done, its one button, once every pad has pressed;
// B leaves at any time. A pad that has pressed is
// ticked; the rest say "Press A", in their own pad's name for it. Under a
// suspended game a muted line says the game keeps its order until it's
// started again.
import QtQuick

Fader {
    id: ord

    readonly property real u: root.u
    readonly property var info: backend.order
    readonly property var pads: info.pads || []
    readonly property bool roomy: pads.length <= 2
    readonly property bool tight: pads.length >= 5
    readonly property real rowH: (roomy ? 104 : 80) * u

    TaskPane {
        objectName: "orderPage"

        Item {
            width: parent.width
            height: 70.4 * ord.u
            Text {
                objectName: "orderTitle"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: ord.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * ord.u
                font.letterSpacing: -0.64 * ord.u
            }
        }

        Item { width: 1; height: (ord.tight ? 16 : 24) * ord.u }

        // What to do: 32 px, lines 1.4 high, balanced, no wider than 820 px.
        Item {
            width: parent.width
            height: line.lineCount * 44.8 * ord.u
            FontMetrics {
                id: fm
                font: line.font
            }
            Text {
                id: line
                objectName: "orderLine"
                anchors.horizontalCenter: parent.horizontalCenter
                y: (44.8 * ord.u - fm.height) / 2
                width: Theme.balanced(text, 820 * ord.u, fm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 44.8 * ord.u
                textFormat: Text.PlainText
                text: ord.info.line || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * ord.u
            }
        }

        // Under a suspended game: when the order reaches it.
        Item {
            visible: note.text !== ""
            width: parent.width
            height: visible ? note.height + 12 * ord.u : 0
            Text {
                id: note
                objectName: "orderNote"
                anchors.horizontalCenter: parent.horizontalCenter
                y: 12 * ord.u
                width: Math.min(implicitWidth, 820 * ord.u)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: ord.info.note || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * ord.u
            }
        }

        Item { width: 1; height: (ord.roomy ? 56 : ord.tight ? 24 : 40) * ord.u }

        // The pads, in their new order, on one raised panel, rounded, 2 px
        // of ground between them.
        Item {
            width: parent.width
            height: rows.height

            Rectangle {
                anchors.fill: parent
                radius: 24 * ord.u
                color: Theme.raised
            }

            Column {
                id: rows
                objectName: "orderRows"
                width: parent.width
                spacing: 2 * ord.u

                Repeater {
                    model: ord.pads
                    delegate: Item {
                        id: row
                        required property int index
                        required property var modelData
                        objectName: "orderRow"
                        width: parent.width
                        height: ord.rowH

                        Rectangle {
                            visible: row.index > 0
                            y: -2 * ord.u
                            width: parent.width
                            height: 2 * ord.u
                            color: Theme.ground
                        }
                        Icon {
                            id: padIcon
                            x: 32 * ord.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: 44 * ord.u
                            height: width
                            path: Theme.icons.pad
                            color: Theme.text
                            stroke: 1.7
                        }
                        // Its name, cut short if it must be, then its
                        // player: "Pro Controller · Player 1".
                        Row {
                            id: words
                            readonly property real room: row.width - x - 32 * ord.u
                                - (status.visible ? status.width + 24 * ord.u : tick.width + 20 * ord.u)
                            x: padIcon.x + padIcon.width + 20 * ord.u
                            anchors.verticalCenter: parent.verticalCenter
                            Text {
                                objectName: "orderRowLabel"
                                width: Math.min(implicitWidth, words.room - player.width)
                                elide: Text.ElideRight
                                textFormat: Text.PlainText
                                text: row.modelData.label
                                color: Theme.text
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 30 * ord.u
                            }
                            Text {
                                id: player
                                visible: text !== ""
                                textFormat: Text.PlainText
                                text: row.modelData.player ? " · " + row.modelData.player : ""
                                color: Theme.text
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 30 * ord.u
                            }
                        }
                        Icon {
                            id: tick
                            visible: row.modelData.tone === "ok"
                            anchors.right: parent.right
                            anchors.rightMargin: 32 * ord.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: 36 * ord.u
                            height: width
                            path: Theme.icons.check
                            color: Theme.text
                            stroke: 2
                        }
                        Text {
                            id: status
                            objectName: "orderRowStatus"
                            visible: text !== ""
                            anchors.right: parent.right
                            anchors.rightMargin: 32 * ord.u
                            anchors.verticalCenter: parent.verticalCenter
                            textFormat: Text.PlainText
                            text: row.modelData.status
                            color: Theme.muted
                            font.family: Theme.sans
                            font.weight: Theme.medium
                            font.pixelSize: 28 * ord.u
                        }
                    }
                }
            }
        }

        Item { width: 1; height: (ord.roomy ? 64 : ord.tight ? 32 : 48) * ord.u }

        // Done comes only once every pad has pressed, and
        // then has the focus. Its place is kept meanwhile, so nothing moves
        // when it comes.
        Item {
            width: parent.width
            height: 84 * ord.u
            Ringed {
                id: done
                objectName: "orderDone"
                visible: (ord.info.done || "") !== ""
                anchors.horizontalCenter: parent.horizontalCenter
                width: Math.max(300 * ord.u, doneLabel.implicitWidth + 64 * ord.u)
                height: 84 * ord.u
                focused: ord.info.ready !== false
                fill: focused ? Theme.accent : Theme.raised2
                Text {
                    id: doneLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: ord.info.done || ""
                    color: parent.focused ? parent.labelColor : Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 32 * ord.u
                }
            }
        }
    }
}
