// Developer mode, laid out as the pairing screen: centred,
// 960 px wide, the title and a line under it, then what it is now. On,
// the command a computer runs to pair (couchmix pair) big on a raised
// panel, then what's on, as Settings' rows: a label, and what it is at
// the right. Turning on or off, a row with the pairing screen's spinner.
// Then a note, and the buttons side by side as a dialog's, the focused
// one enlarged. It moves up to fit. A computer's pairing prompt isn't
// drawn here: it's a dialog (Dialog.qml), over every screen.
import QtQuick

Fader {
    id: dev

    readonly property real u: root.u
    readonly property var info: backend.devmode
    readonly property var rows: info.rows || []
    readonly property var buttons: info.buttons || []
    readonly property string status: info.status || ""
    readonly property bool hasStatus: status !== ""
    readonly property bool hasCommand: (info.command || "") !== ""
    readonly property bool turning: hasStatus && dev.active && root.live
    readonly property string track: "M12 4a8 8 0 1 1 0 16a8 8 0 1 1 0-16z"
    readonly property string arcPath: "M12 4a8 8 0 0 1 8 8"

    // On a raised panel: muted, and coral as fitted against it.
    function ink(tone) {
        return tone === "coral" ? Theme.coral : tone === "muted" ? Theme.muted : Theme.text
    }

    TaskPane {
        objectName: "devPage"

        Item {
            width: parent.width
            height: 70.4 * dev.u
            Text {
                objectName: "devTitle"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: dev.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * dev.u
                font.letterSpacing: -0.64 * dev.u
            }
        }

        Item { width: 1; height: 24 * dev.u; visible: line.text !== "" }

        // 32 px, lines 1.4 high, balanced, no wider than 820 px.
        Item {
            visible: line.text !== ""
            width: parent.width
            height: line.lineCount * 44.8 * dev.u
            FontMetrics {
                id: fm
                font: line.font
            }
            Text {
                id: line
                objectName: "devLine"
                anchors.horizontalCenter: parent.horizontalCenter
                y: (44.8 * dev.u - fm.height) / 2
                width: Theme.balanced(text, 820 * dev.u, fm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 44.8 * dev.u
                textFormat: Text.PlainText
                text: dev.info.line || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * dev.u
            }
        }

        Item { width: 1; height: (dev.hasCommand ? 32 : 48) * dev.u }

        // What to run on a computer, on a raised panel: the screen's own,
        // so it's the biggest thing here after the title.
        Rectangle {
            objectName: "devCommandPanel"
            visible: dev.hasCommand
            width: parent.width
            height: 112 * dev.u
            radius: 24 * dev.u
            color: Theme.raised
            Text {
                objectName: "devCommand"
                anchors.centerIn: parent
                width: Math.min(implicitWidth, parent.width - 80 * dev.u)
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: dev.info.command || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 56 * dev.u
            }
        }

        Item { width: 1; height: 24 * dev.u; visible: dev.hasCommand && dev.rows.length > 0 }

        // Turning developer mode on or off.
        Rectangle {
            objectName: "devStatus"
            visible: dev.hasStatus
            width: parent.width
            height: Math.max(104 * dev.u, words.height + 40 * dev.u)
            radius: 24 * dev.u
            color: Theme.raised

            Item {
                id: mark
                x: 32 * dev.u
                anchors.verticalCenter: parent.verticalCenter
                width: 44 * dev.u
                height: width
                Icon {
                    anchors.fill: parent
                    path: dev.track
                    color: Theme.raised2
                    stroke: 2.2
                }
                Icon {
                    anchors.fill: parent
                    path: dev.arcPath
                    color: Theme.muted
                    stroke: 2.2
                    RotationAnimator on rotation {
                        running: dev.turning
                        from: 0
                        to: 360
                        duration: 1400
                        loops: Animation.Infinite
                        onRunningChanged: backend.anim("devmode", running)
                    }
                }
            }
            Text {
                id: words
                objectName: "devStatusText"
                x: mark.x + mark.width + 20 * dev.u
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - x - 32 * dev.u
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: dev.status
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 30 * dev.u
                lineHeight: 1.2
            }
        }

        // What's on, as Settings' rows: 72 px, 2 px of ground between them.
        Item {
            objectName: "devRows"
            visible: dev.rows.length > 0
            width: parent.width
            height: list.height
            Rectangle {
                anchors.fill: parent
                radius: 20 * dev.u
                color: Theme.raised
            }
            Column {
                id: list
                width: parent.width
                spacing: 2 * dev.u
                Repeater {
                    model: dev.rows
                    delegate: Item {
                        required property int index
                        required property var modelData
                        width: list.width
                        height: 72 * dev.u
                        Rectangle {
                            visible: parent.index > 0
                            y: -2 * dev.u
                            width: parent.width
                            height: 2 * dev.u
                            color: Theme.ground
                        }
                        Text {
                            id: label
                            x: 32 * dev.u
                            anchors.verticalCenter: parent.verticalCenter
                            textFormat: Text.PlainText
                            text: parent.modelData.label
                            color: Theme.text
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 30 * dev.u
                        }
                        Text {
                            objectName: "devRowDetail"
                            anchors.right: parent.right
                            anchors.rightMargin: 32 * dev.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(implicitWidth, parent.width - label.width - 96 * dev.u)
                            horizontalAlignment: Text.AlignRight
                            elide: Text.ElideMiddle
                            textFormat: Text.PlainText
                            text: parent.modelData.detail
                            color: dev.ink(parent.modelData.tone)
                            font.family: Theme.sans
                            font.weight: Theme.medium
                            font.pixelSize: 28 * dev.u
                        }
                    }
                }
            }
        }

        Item { width: 1; height: 24 * dev.u; visible: note.text !== "" }

        // 28 px, balanced as the line is.
        Item {
            visible: note.text !== ""
            width: parent.width
            height: note.height
            FontMetrics {
                id: noteFm
                font: note.font
            }
            Text {
                id: note
                objectName: "devNote"
                anchors.horizontalCenter: parent.horizontalCenter
                width: Theme.balanced(text, parent.width, noteFm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: dev.info.note || ""
                color: Theme.coral
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * dev.u
                lineHeight: 1.2
            }
        }

        Item { width: 1; height: 56 * dev.u; visible: dev.buttons.length > 0 }

        Row {
            visible: dev.buttons.length > 0
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 24 * dev.u
            Repeater {
                model: dev.buttons
                delegate: Ringed {
                    required property int index
                    required property var modelData
                    objectName: "devButton"
                    width: 380 * dev.u
                    height: 84 * dev.u
                    focused: !root.modalOpen && index === dev.info.focus
                    fill: focused ? Theme.accent : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * dev.u
                    }
                }
            }
        }
    }
}
