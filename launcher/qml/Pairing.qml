// The pairing screen ("Connect a controller"): while it's up couchmix-bt
// pairs every pad put in pairing mode, and each shows here with its player number, along with the pads
// already connected (ticked). The last line says it's looking, its
// spinner turning while a session runs, or what's wrong. It stays until
// B, or Done. During play the same controls sit over the frozen game,
// with explicit Resume and Home actions.
//
// Centred, 960 px wide: the title, what to do, the pads and the line that's
// looking (104 px rows, 80 px from three on, and 68 px for five), then Done.
import QtQuick

Fader {
    id: pair

    readonly property real u: root.u
    readonly property var info: backend.pairing
    readonly property bool overlay: info.overlay === true
    readonly property var pads: info.pads || []
    readonly property bool roomy: pads.length <= 2
    readonly property bool tight: pads.length >= 5
    readonly property real rowH: (overlay ? (roomy ? 88 : 68) : roomy ? 104 : tight ? 68 : 80) * u
    readonly property bool bad: info.tone === "bad"
    readonly property bool live: active && !root.frozen && !root.asleep
    readonly property bool turning: info.active === true && !bad && live
    // The game is already stopped. Fade the panel in once Qt is drawing
    // again, and clear immediately on Resume, even during the fade.
    readonly property bool panelLive: overlay && live
    property real reveal: 1
    onPanelLiveChanged: {
        if (panelLive)
            enter.restart()
        else
            enter.complete()
    }
    NumberAnimation {
        id: enter
        target: pair
        property: "reveal"
        from: 0
        to: 1
        duration: Theme.fade
        easing.type: Easing.OutCubic
        onRunningChanged: backend.anim("screen", running)
    }
    // The spinner's ring and the arc that turns on it.
    readonly property string track: "M12 4a8 8 0 1 1 0 16a8 8 0 1 1 0-16z"
    readonly property string arcPath: "M12 4a8 8 0 0 1 8 8"

    // A pad's status, on the raised panel: coral as fitted against it.
    function ink(tone) {
        return tone === "bad" ? Theme.coral : tone === "ok" ? Theme.text : Theme.muted
    }

    ModalBackdrop {
        objectName: "pairScrim"
        visible: pair.overlay
        opacity: pair.reveal
    }
    ModalPanel {
        objectName: "pairPanel"
        anchors.fill: page
        visible: pair.overlay
        opacity: pair.reveal
    }
    TaskPane {
        id: page
        objectName: "pairPage"
        centered: pair.overlay
        opacity: pair.reveal

        Item {
            visible: pair.overlay
            width: parent.width
            height: 68 * pair.u
            Image {
                width: 176 * pair.u
                height: width * 60 / 292
                source: Theme.light ? "../assets/brand/couchmix-emerald.png" : "../assets/brand/couchmix-lilac.png"
                Accessible.name: "Couchmix"
            }
            Row {
                anchors.right: parent.right
                spacing: 6 * pair.u
                Icon {
                    width: 36 * pair.u
                    height: width
                    path: Theme.icons.pause
                    color: Theme.muted
                    stroke: 3
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: "Game paused"
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 26 * pair.u
                }
            }
        }

        Item {
            width: parent.width
            height: (pair.overlay ? 58 : 70.4) * pair.u
            Text {
                objectName: "pairTitle"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: pair.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: (pair.overlay ? 52 : 64) * pair.u
                font.letterSpacing: -0.64 * pair.u
            }
        }

        Item { width: 1; height: (pair.overlay || pair.tight ? 16 : 24) * pair.u }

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

        Item { width: 1; height: (pair.overlay ? 32 : pair.roomy ? 56 : pair.tight ? 24 : 40) * pair.u }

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
                    visible: (pair.info.status || "") !== ""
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

        Item { width: 1; height: (pair.overlay ? 40 : pair.roomy ? 64 : pair.tight ? 20 : 48) * pair.u }

        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 60 * pair.u
            Row {
                visible: pair.overlay
                anchors.verticalCenter: parent.verticalCenter
                spacing: 14 * pair.u
                Glyph { label: pair.info.back || "" }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: "Go to Home"
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 30 * pair.u
                }
            }
            Ringed {
                id: done
                objectName: "pairDone"
                width: 300 * pair.u
                height: 84 * pair.u
                enabled: !pair.overlay || pair.info.ready === true
                focused: enabled && !root.modalOpen
                fill: focused ? Theme.accent : Theme.raised
                Row {
                    anchors.centerIn: parent
                    spacing: 14 * pair.u
                    Glyph {
                        visible: pair.overlay
                        label: pair.info.confirm || ""
                        opacity: done.enabled ? 1 : 0.5
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: pair.info.done || "Done"
                        color: done.enabled ? done.labelColor : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * pair.u
                    }
                }
            }
        }
    }
}
