// The first-time setup's conditional TV check (shown right after pairing
// when the TV isn't already cleanly in its automatic 1080p60 mode), laid
// out as the pairing screen: centred, the title "Does this look right?",
// a line saying the mode the TV is in, and two buttons as a dialog has
// them, side by side: Keep, focused, and Choose another, which opens the
// TV mode picker over it. Keep moves on to the next setup step. The top
// bar says the step.
import QtQuick

Fader {
    id: tv

    readonly property real u: root.u
    readonly property var info: backend.setuptv
    readonly property var buttons: info.buttons || []

    TaskPane {
        objectName: "setupTvPage"

        Item {
            width: parent.width
            height: 70.4 * tv.u
            Text {
                objectName: "setupTvTitle"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: tv.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * tv.u
                font.letterSpacing: -0.64 * tv.u
            }
        }

        Item { width: 1; height: 24 * tv.u }

        Item {
            width: parent.width
            height: line.lineCount * 44.8 * tv.u
            FontMetrics {
                id: fm
                font: line.font
            }
            Text {
                id: line
                objectName: "setupTvLine"
                anchors.horizontalCenter: parent.horizontalCenter
                y: (44.8 * tv.u - fm.height) / 2
                width: Theme.balanced(text, 820 * tv.u, fm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 44.8 * tv.u
                textFormat: Text.PlainText
                text: tv.info.line || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * tv.u
            }
        }

        Item { width: 1; height: 72 * tv.u }

        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 24 * tv.u
            Repeater {
                model: tv.buttons
                delegate: Ringed {
                    required property int index
                    required property var modelData
                    objectName: "setupTvButton"
                    width: 380 * tv.u
                    height: 84 * tv.u
                    focused: !root.modalOpen && index === (tv.info.focus || 0)
                    fill: focused ? Theme.accent : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * tv.u
                    }
                }
            }
        }
    }
}
