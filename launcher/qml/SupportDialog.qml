// One scannable code at a time. The phone navigates to the full URL.
import QtQuick

Item {
    id: support
    readonly property real u: root.u
    readonly property var info: backend.dialog

    ModalBackdrop {}

    ModalPanel {
        id: panel
        objectName: "supportPanel"
        anchors.centerIn: parent
        width: 1440 * support.u
        height: Math.max(code.height, words.height) + 2 * padding

        QrCode {
            id: code
            objectName: "supportQr"
            x: panel.padding
            anchors.verticalCenter: parent.verticalCenter
            width: 540 * support.u
            height: width
            qrData: support.info.qr || ({})
        }

        Column {
            id: words
            x: code.x + code.width + 64 * support.u
            anchors.verticalCenter: parent.verticalCenter
            width: panel.width - x - panel.padding
            spacing: 16 * support.u

            Text {
                text: "Support developer"
                textFormat: Text.PlainText
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * support.u
                color: Theme.accent
            }
            Text {
                objectName: "supportGame"
                width: parent.width
                text: support.info.title || ""
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: (text.length > 100 ? 22 : text.length > 40 ? 34 : 52) * support.u
                color: Theme.text
            }
            Item { width: 1; height: 12 * support.u }
            Text {
                width: parent.width
                text: "Scan with your phone to support the developer at"
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 30 * support.u
                color: Theme.muted
            }
            Text {
                objectName: "supportHost"
                width: parent.width
                text: support.info.host || ""
                textFormat: Text.PlainText
                wrapMode: Text.WrapAnywhere
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: (text.length > 100 ? 28 : 40) * support.u
                color: Theme.text
            }
            Item { width: 1; height: 24 * support.u }
            Ringed {
                width: 336 * support.u
                height: 84 * support.u
                focused: support.visible
                fill: Theme.accent
                Text {
                    anchors.centerIn: parent
                    text: "Done"
                    textFormat: Text.PlainText
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 30 * support.u
                    color: parent.labelColor
                }
            }
        }
    }
}
