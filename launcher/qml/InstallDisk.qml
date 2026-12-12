import QtQuick

Fader {
    id: tv

    readonly property real u: root.u
    readonly property var info: backend.install
    readonly property string elementName: "installDisk"
    readonly property var buttons: info.buttons || []

    TaskPane {
        objectName: tv.elementName + "Page"

        Item {
            width: parent.width
            height: 70.4 * tv.u
            Text {
                objectName: tv.elementName + "Title"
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
                objectName: tv.elementName + "Line"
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

        Item { width: 1; height: 36 * tv.u }

        Text {
            visible: text !== ""
            anchors.horizontalCenter: parent.horizontalCenter
            text: tv.info.drive || ""
            textFormat: Text.PlainText
            color: Theme.text
            font.family: Theme.sans
            font.pixelSize: 32 * tv.u
        }
        Text {
            visible: tv.info.progress >= 0
            textFormat: Text.PlainText
            anchors.horizontalCenter: parent.horizontalCenter
            text: visible ? Math.round(tv.info.progress) + "%" : ""
            color: Theme.text
            font.pixelSize: 36 * tv.u
        }
        Grid {
            columns: 1
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 12 * tv.u
            Repeater {
                model: tv.buttons
                delegate: Ringed {
                    required property int index
                    required property var modelData
                    objectName: tv.elementName + "Button"
                    width: 920 * tv.u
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
        Item { visible: hint.visible; width: 1; height: 24 * tv.u }
        Text {
            id: hint
            objectName: tv.elementName + "Hint"
            visible: text !== ""
            anchors.horizontalCenter: parent.horizontalCenter
            width: Math.min(implicitWidth, 920 * tv.u)
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: tv.info.hint || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 26 * tv.u
        }
    }
}
