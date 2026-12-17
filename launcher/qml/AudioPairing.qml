// The Bluetooth picker under Sound. The backend keeps the selection by
// address as devices appear and signal strengths change.
import QtQuick

Fader {
    id: audio

    readonly property real u: root.u
    readonly property var info: backend.audiopair || ({})
    readonly property var rows: info.rows || []
    readonly property var selected: rows[info.index] || ({})
    readonly property bool scanning: !!info.scanning && !info.note

    component Caption: Text {
        anchors.verticalCenter: parent.verticalCenter
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * audio.u
    }

    TaskPane {
        objectName: "audioPairPage"

        Text {
            objectName: "audioPairTitle"
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            textFormat: Text.PlainText
            text: "Pair headphones or speaker"
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 64 * audio.u
            font.letterSpacing: -0.64 * audio.u
        }
        Text {
            id: instructions
            anchors.horizontalCenter: parent.horizontalCenter
            topPadding: 16 * audio.u
            bottomPadding: 24 * audio.u
            width: Theme.balanced(text, 820 * audio.u, fm)
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: "Put your device in pairing mode, then select it below."
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 32 * audio.u
            lineHeight: 1.15
            FontMetrics { id: fm; font: instructions.font }
        }

        Rectangle {
            width: parent.width
            height: list.height
            color: Theme.raised
            radius: 24 * audio.u

            Column {
                id: list
                objectName: "audioPairRows"
                width: parent.width
                spacing: 2 * audio.u

                Item {
                    width: list.width
                    height: Math.max((audio.rows.length ? 72 : 104) * audio.u, status.height + 24 * audio.u)

                    Icon {
                        id: mark
                        x: 32 * audio.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 44 * audio.u
                        height: width
                        visible: audio.scanning || !!audio.info.note
                        color: audio.info.note ? Theme.coral : Theme.raised2
                        path: audio.info.note ? Theme.icons.bad : "M12 4a8 8 0 1 1 0 16a8 8 0 1 1 0-16z"
                        stroke: 2.2
                        Icon {
                            anchors.fill: parent
                            visible: audio.scanning
                            path: "M12 4a8 8 0 0 1 8 8"
                            color: Theme.muted
                            stroke: 2.2
                            RotationAnimator on rotation {
                                running: audio.active && audio.scanning && root.live
                                from: 0
                                to: 360
                                duration: 1400
                                loops: Animation.Infinite
                                onRunningChanged: backend.anim("pairing", running)
                            }
                        }
                    }
                    Caption {
                        id: status
                        objectName: "audioPairStatus"
                        x: mark.visible ? mark.x + mark.width + 20 * audio.u : mark.x
                        width: Math.max(0, more.x - x - 20 * audio.u)
                        wrapMode: Text.Wrap
                        text: audio.info.note || (audio.scanning ? "Looking for Bluetooth devices..." : "Nearby devices")
                        color: audio.info.note ? Theme.coral : Theme.muted
                    }
                    Caption {
                        id: more
                        objectName: "audioPairMore"
                        anchors.right: parent.right
                        anchors.rightMargin: 32 * audio.u
                        color: Theme.muted
                        text: audio.info.total > audio.rows.length
                              ? (audio.info.offset + 1) + "–" + (audio.info.offset + audio.rows.length)
                                + " of " + audio.info.total : ""
                    }
                }

                Repeater {
                    model: audio.rows.length
                    delegate: Ringed {
                        id: row
                        required property int index
                        readonly property var device: audio.rows[index] || ({})
                        readonly property bool failed: !!device.error
                        objectName: "audioPairRow"
                        width: list.width
                        height: 72 * audio.u
                        focused: audio.active && !root.modalOpen && audio.info.index === index
                        fill: focused ? Theme.accent : "transparent"

                        Rectangle {
                            z: -1
                            y: -height
                            width: parent.width
                            height: 2 * audio.u
                            color: Theme.ground
                        }
                        Icon {
                            id: headphones
                            x: 32 * audio.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: 44 * audio.u
                            height: width
                            path: Theme.icons.headphones
                            color: row.labelColor
                            stroke: 1.7
                        }
                        Caption {
                            objectName: "audioPairRowLabel"
                            x: headphones.x + headphones.width + 20 * audio.u
                            width: Math.max(0, detail.x - x - 24 * audio.u)
                            text: row.device.name || row.device.address || ""
                            maximumLineCount: 1
                            elide: Text.ElideRight
                            font.pixelSize: 30 * audio.u
                            font.weight: Theme.semibold
                            color: row.labelColor
                        }
                        Caption {
                            id: detail
                            objectName: "audioPairRowStatus"
                            anchors.right: bars.left
                            anchors.rightMargin: bars.visible ? 24 * audio.u : 0
                            width: Math.min(implicitWidth, row.width * 0.55)
                            elide: Text.ElideRight
                            text: row.device.error || (row.device.state === "pairing" ? "Pairing..."
                                : row.device.state === "connecting" ? "Connecting..." : row.device.paired ? "Saved" : "")
                            color: row.failed ? Theme.coral : row.focused ? Theme.accentInk : Theme.muted
                            // Keep coral legible on the focused row in either theme.
                            Rectangle {
                                z: -1
                                visible: row.failed && row.focused
                                anchors.fill: parent
                                anchors.margins: -8 * audio.u
                                radius: 10 * audio.u
                                color: Theme.raised
                            }
                        }
                        Item {
                            id: bars
                            readonly property int level: row.device.rssi >= -55 ? 4 : row.device.rssi >= -65 ? 3
                                                         : row.device.rssi >= -75 ? 2 : 1
                            anchors.right: parent.right
                            anchors.rightMargin: 32 * audio.u
                            anchors.verticalCenter: parent.verticalCenter
                            visible: typeof row.device.rssi === "number"
                            width: visible ? 36 * audio.u : 0
                            height: 28 * audio.u
                            Repeater {
                                model: 4
                                Rectangle {
                                    required property int index
                                    x: 10 * index * audio.u
                                    anchors.bottom: parent.bottom
                                    width: 6 * audio.u
                                    height: (10 + 6 * index) * audio.u
                                    radius: width / 2
                                    color: row.focused ? Theme.accentInk : Theme.muted
                                    opacity: index < bars.level ? 1 : 0.25
                                }
                            }
                        }
                    }
                }
            }
        }

        Item { width: 1; height: 24 * audio.u }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 14 * audio.u
            Row {
                visible: audio.rows.length > 0 && !audio.info.busy
                spacing: 14 * audio.u
                rightPadding: 36 * audio.u
                Glyph { label: audio.info.confirm || "A" }
                Caption { text: audio.selected.error ? "Try again" : audio.selected.paired ? "Connect" : "Pair" }
            }
            Glyph { label: audio.info.back || "B" }
            Caption { text: "Back" }
        }
    }
}
