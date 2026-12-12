// Joining a Wi-Fi network, laid out as the pairing screen
// (Pairing.qml): centred, 960 px wide, the title, then one row on a raised
// panel saying how it's going (the pairing screen's spinner while it
// joins), then its button once it's done: Done, Next in the first-time
// setup, or Try again after a wrong password. couchmix-system goes back to
// the network that was in use when a join fails: the title says the join
// failed at once, and the row, still turning, how the way back is going.
import QtQuick

Fader {
    id: join

    readonly property real u: root.u
    readonly property var info: backend.wifijoin
    readonly property bool done: info.done === true
    readonly property bool bad: info.tone === "bad"
    readonly property bool turning: !done && join.active && root.live
    readonly property string track: "M12 4a8 8 0 1 1 0 16a8 8 0 1 1 0-16z"
    readonly property string arcPath: "M12 4a8 8 0 0 1 8 8"

    TaskPane {
        objectName: "joinPage"

        Item {
            width: parent.width
            height: 70.4 * join.u
            Text {
                objectName: "joinTitle"
                anchors.centerIn: parent
                width: Math.min(implicitWidth, parent.width)
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: join.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * join.u
                font.letterSpacing: -0.64 * join.u
            }
        }

        Item { width: 1; height: 56 * join.u }

        // How it's going, on one raised panel.
        Rectangle {
            objectName: "joinRow"
            width: parent.width
            height: Math.max(104 * join.u, status.height + 40 * join.u)
            radius: 24 * join.u
            color: Theme.raised

            Item {
                id: mark
                x: 32 * join.u
                anchors.verticalCenter: parent.verticalCenter
                width: 44 * join.u
                height: width
                Icon {
                    anchors.fill: parent
                    visible: !join.done
                    path: join.track
                    color: Theme.raised2
                    stroke: 2.2
                }
                Icon {
                    anchors.fill: parent
                    visible: !join.done
                    path: join.arcPath
                    color: Theme.muted
                    stroke: 2.2
                    RotationAnimator on rotation {
                        running: join.turning
                        from: 0
                        to: 360
                        duration: 1400
                        loops: Animation.Infinite
                        onRunningChanged: backend.anim("joining", running)
                    }
                }
                Icon {
                    anchors.fill: parent
                    visible: join.done
                    path: join.bad ? Theme.icons.bad : Theme.icons.check
                    color: join.bad ? Theme.coral : Theme.text
                    stroke: 2
                }
            }
            Text {
                id: status
                objectName: "joinStatus"
                x: mark.x + mark.width + 20 * join.u
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - x - 32 * join.u
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: join.info.line || (join.done ? "Connected" : "")
                color: join.bad ? Theme.coral : join.done ? Theme.text : Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 30 * join.u
                lineHeight: 1.2
            }
        }

        Item { width: 1; height: 64 * join.u; visible: action.visible }

        Item {
            id: action
            visible: join.done && (join.info.button || "") !== ""
            width: parent.width
            height: 84 * join.u
            Ringed {
                objectName: "joinButton"
                anchors.horizontalCenter: parent.horizontalCenter
                width: 300 * join.u
                height: 84 * join.u
                focused: true
                fill: focused ? Theme.accent : Theme.raised
                Text {
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: join.info.button || ""
                    color: parent.labelColor
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 32 * join.u
                }
            }
        }
    }
}
