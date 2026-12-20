// Static hardware performance check screen (first-boot setup, pre-Home
// hardware change check, and Settings -> About -> Re-run performance test).
// Deliberately contains zero animations while running so Qt Quick stays idle
// and does not compete with couchmix-hw-bench for GPU or CPU time.
import QtQuick

Fader {
    id: bench

    readonly property real u: root.u
    readonly property var info: backend.hwbench
    readonly property var buttons: info.buttons || []
    readonly property bool bad: info.tone === "bad"
    readonly property bool ok: info.tone === "ok"

    TaskPane {
        objectName: "hwbenchPage"

        Item {
            width: parent.width
            height: 70.4 * bench.u
            Text {
                objectName: "hwbenchTitle"
                anchors.centerIn: parent
                width: Math.min(implicitWidth, parent.width)
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: bench.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * bench.u
                font.letterSpacing: -0.64 * bench.u
            }
        }

        Item { width: 1; height: 48 * bench.u }

        Rectangle {
            objectName: "hwbenchRow"
            width: parent.width
            height: Math.max(112 * bench.u, status.height + 48 * bench.u)
            radius: 24 * bench.u
            color: Theme.raised

            Text {
                id: status
                objectName: "hwbenchLine"
                anchors.centerIn: parent
                width: parent.width - 72 * bench.u
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: bench.info.line || ""
                color: bench.bad ? Theme.coral : bench.ok ? Theme.text : Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 30 * bench.u
                lineHeight: 1.3
            }
        }

        Item { width: 1; height: 64 * bench.u; visible: bench.buttons.length > 0 }

        Row {
            visible: bench.buttons.length > 0
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 24 * bench.u
            Repeater {
                model: bench.buttons
                delegate: Ringed {
                    required property int index
                    required property var modelData
                    objectName: "hwbenchButton"
                    width: 360 * bench.u
                    height: 84 * bench.u
                    focused: !root.modalOpen && index === (bench.info.focus || 0)
                    fill: focused ? Theme.accent : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * bench.u
                    }
                }
            }
        }
    }
}
