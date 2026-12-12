// The pairing screen ("Connect a controller"): while it's up couchmix-bt
// pairs every pad put in pairing mode, and each shows here with its player number, along with the pads
// already connected (ticked). The last line says it's looking, its
// spinner turning while a session runs, or what's wrong. It stays until
// B, or Done (its one button, so it always has the focus).
//
// Centred, 960 px wide: the title, what to do, the pads and the line that's
// looking (104 px rows, 80 px from three on, and 68 px for five), then Done.
import QtQuick

Fader {
    id: pair

    readonly property real u: root.u
    readonly property var info: backend.pairing
    readonly property var pads: info.pads || []
    readonly property bool roomy: pads.length <= 2
    readonly property bool tight: pads.length >= 5
    readonly property real rowH: (roomy ? 104 : tight ? 68 : 80) * u
    readonly property bool bad: info.tone === "bad"
    readonly property bool turning: info.active === true && !bad && pair.active && root.live
    // The spinner's ring and the arc that turns on it.
    readonly property string track: "M12 4a8 8 0 1 1 0 16a8 8 0 1 1 0-16z"
    readonly property string arcPath: "M12 4a8 8 0 0 1 8 8"

    // A pad's status, on the raised panel: coral as fitted against it.
    function ink(tone) {
        return tone === "bad" ? Theme.coral : tone === "ok" ? Theme.text : Theme.muted
    }

    TaskPane {
        objectName: "pairPage"

        // The title, 64 px on a line 1.1 high.
        Item {
            width: parent.width
            height: 70.4 * pair.u
            Text {
                objectName: "pairTitle"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: pair.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * pair.u
                font.letterSpacing: -0.64 * pair.u
            }
        }

        Item { width: 1; height: (pair.tight ? 16 : 24) * pair.u }

        // What to do: 32 px, lines 1.4 high, no wider than 820 px, its
        // lines balanced as CSS's text-wrap: balance does.
        Item {
            width: parent.width
            height: line.lineCount * 44.8 * pair.u
            TextMetrics {
                id: whole
                font: line.font
                text: line.text
            }
            FontMetrics {
                id: fm
                font: line.font
            }
            Text {
                id: line
                objectName: "pairLine"
                readonly property real most: 820 * pair.u
                readonly property int lines: Math.max(1, Math.ceil(whole.advanceWidth / most))
                anchors.horizontalCenter: parent.horizontalCenter
                // Lines are laid out fm.height apart, in rows 44.8 px high:
                // each one's leading is split above and below it.
                y: (44.8 * pair.u - fm.height) / 2
                width: Math.min(most, whole.advanceWidth / lines + 0.6 * font.pixelSize)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 44.8 * pair.u
                textFormat: Text.PlainText
                text: pair.info.line || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * pair.u
            }
        }

        Item { width: 1; height: (pair.roomy ? 56 : pair.tight ? 24 : 40) * pair.u }

        // The pads, then the line that's looking: on one raised panel,
        // rounded, 2 px of ground between them.
        Item {
            width: parent.width
            height: rows.height

            Rectangle {
                anchors.fill: parent
                radius: 24 * pair.u
                color: Theme.raised
            }

            Column {
                id: rows
                objectName: "pairRows"
                width: parent.width
                spacing: 2 * pair.u

                Repeater {
                    model: pair.pads
                    delegate: Item {
                        id: row
                        required property int index
                        required property var modelData
                        objectName: "pairRow"
                        width: parent.width
                        height: pair.rowH

                        Rectangle {
                            visible: row.index > 0
                            y: -2 * pair.u
                            width: parent.width
                            height: 2 * pair.u
                            color: Theme.ground
                        }
                        Icon {
                            id: padIcon
                            x: 32 * pair.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: 44 * pair.u
                            height: width
                            path: Theme.icons.pad
                            color: Theme.text
                            stroke: 1.7
                        }
                        // Its name, cut short if it must be, then its
                        // player: "Pro Controller · Player 1".
                        Row {
                            id: words
                            readonly property real room: row.width - x - 32 * pair.u
                                - (status.visible ? status.width + 24 * pair.u : tick.width + 20 * pair.u)
                            x: padIcon.x + padIcon.width + 20 * pair.u
                            anchors.verticalCenter: parent.verticalCenter
                            Text {
                                objectName: "pairRowLabel"
                                width: Math.min(implicitWidth, words.room - player.width)
                                elide: Text.ElideRight
                                textFormat: Text.PlainText
                                text: row.modelData.label
                                color: Theme.text
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 30 * pair.u
                            }
                            Text {
                                id: player
                                visible: text !== ""
                                textFormat: Text.PlainText
                                text: row.modelData.player ? " · " + row.modelData.player : ""
                                color: Theme.text
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 30 * pair.u
                            }
                        }
                        Icon {
                            id: tick
                            visible: row.modelData.tone === "ok"
                            anchors.right: parent.right
                            anchors.rightMargin: 32 * pair.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: 36 * pair.u
                            height: width
                            path: Theme.icons.check
                            color: Theme.text
                            stroke: 2
                        }
                        Text {
                            id: status
                            objectName: "pairRowStatus"
                            visible: text !== ""
                            anchors.right: parent.right
                            anchors.rightMargin: 32 * pair.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(implicitWidth, parent.width * 0.55)
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: row.modelData.status
                            color: pair.ink(row.modelData.tone)
                            font.family: Theme.sans
                            font.weight: Theme.medium
                            font.pixelSize: 28 * pair.u
                        }
                    }
                }

                // As tall as a pad's row, and taller only for a status that
                // takes two lines.
                Item {
                    objectName: "pairLooking"
                    width: parent.width
                    height: Math.max(pair.rowH, looking.height + 32 * pair.u)

                    Rectangle {
                        visible: pair.pads.length > 0
                        y: -2 * pair.u
                        width: parent.width
                        height: 2 * pair.u
                        color: Theme.ground
                    }

                    // A ring of the raised step with an arc turning on it, or
                    // what's wrong.
                    Item {
                        id: spinner
                        x: 32 * pair.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 44 * pair.u
                        height: width
                        Icon {
                            anchors.fill: parent
                            visible: !pair.bad
                            path: pair.track
                            color: Theme.raised2
                            stroke: 2.2
                        }
                        Icon {
                            id: arc
                            anchors.fill: parent
                            visible: !pair.bad
                            path: pair.arcPath
                            color: Theme.muted
                            stroke: 2.2
                            RotationAnimator on rotation {
                                running: pair.turning
                                from: 0
                                to: 360
                                duration: 1400
                                loops: Animation.Infinite
                                onRunningChanged: backend.anim("pairing", running)
                            }
                        }
                        Icon {
                            anchors.fill: parent
                            visible: pair.bad
                            path: Theme.icons.bad
                            color: Theme.coral
                            stroke: 2
                        }
                    }
                    Text {
                        id: looking
                        objectName: "pairStatus"
                        x: spinner.x + spinner.width + 20 * pair.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - x - 32 * pair.u
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                        text: pair.info.status || ""
                        color: pair.bad ? Theme.coral : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 30 * pair.u
                    }
                }
            }
        }

        Item { width: 1; height: (pair.roomy ? 64 : pair.tight ? 20 : 48) * pair.u }

        Ringed {
            objectName: "pairDone"
            anchors.horizontalCenter: parent.horizontalCenter
            width: 300 * pair.u
            height: 84 * pair.u
            focused: !root.modalOpen
            fill: focused ? Theme.accent : Theme.raised
            Text {
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: pair.info.done || "Done"
                color: parent.labelColor
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 32 * pair.u
            }
        }
    }
}
