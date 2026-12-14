// A single page-scoped QR. The supervisor owns linking and access checks.
import QtQuick

Item {
    id: dialog
    readonly property real u: root.u
    readonly property var info: backend.dialog.kind === "itch" ? backend.dialog : ({})
    readonly property bool hasCode: (info.qr || {}).size > 0
    readonly property real panelTop: panel.y

    ModalBackdrop {}

    component Copy: Text {
        width: parent.width
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 32 * dialog.u
        visible: text !== ""
    }

    ModalPanel {
        id: panel
        objectName: "itchPanel"
        anchors.centerIn: parent
        width: (dialog.hasCode ? 1560 : 1040) * dialog.u
        height: Math.max(dialog.hasCode ? code.height : 0, words.height) + 2 * padding

        QrCode {
            id: code
            objectName: "itchQr"
            visible: dialog.hasCode
            x: panel.padding
            anchors.verticalCenter: parent.verticalCenter
            width: 554 * dialog.u
            height: width
            qrData: dialog.info.qr || ({})
        }

        Column {
            id: words
            x: panel.padding + (dialog.hasCode ? code.width + 60 * dialog.u : 0)
            width: panel.width - x - panel.padding
            anchors.verticalCenter: parent.verticalCenter
            spacing: 16 * dialog.u

            Copy {
                objectName: "itchProfile"
                text: "itch.io   ·   " + (dialog.info.profile || "")
                    + (dialog.info.countdown ? "   ·   " + dialog.info.countdown : "")
                color: Theme.accent
                font.pixelSize: 28 * dialog.u
            }

            Copy {
                objectName: "itchTitle"
                text: dialog.info.title || ""
                font.weight: Theme.bold
                font.pixelSize: (text.length > 90 ? 22 : text.length > 40 ? 32 : 44) * dialog.u
            }

            Copy {
                objectName: "itchHost"
                text: (dialog.info.creator ? "@" + dialog.info.creator + "   ·   " : "") + (dialog.info.host || "")
                wrapMode: Text.WrapAnywhere
                color: Theme.muted
                font.pixelSize: (text.length > 60 ? 24 : 30) * dialog.u
            }

            Copy {
                objectName: "itchComparison"
                text: dialog.info.comparison || ""
                wrapMode: Text.NoWrap
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 18 * dialog.u
                font.pixelSize: 62 * dialog.u
                font.weight: Theme.bold
                font.letterSpacing: (text.length > 12 ? 1 : 8) * dialog.u
            }

            Copy {
                objectName: "itchWarning"
                text: dialog.info.body || ""
                font.pixelSize: (text.length > 125 ? 28 : 34) * dialog.u
            }

            Copy {
                objectName: "itchHelp"
                text: dialog.info.help || ""
                color: Theme.muted
                font.weight: Theme.medium
                font.pixelSize: 26 * dialog.u
            }

            ProgressBar {
                visible: dialog.info.state === "waiting" || dialog.info.state === "checkout"
                width: parent.width
                height: 10 * dialog.u
                value: -1
                live: visible && root.live
            }

            Item { width: 1; height: 8 * dialog.u }

            Row {
                spacing: 18 * dialog.u

                Repeater {
                    model: dialog.info.yes ? ["yes", "no"] : ["no"]
                    delegate: Ringed {
                        required property string modelData
                        objectName: "itchButton"
                        width: (modelData === "yes" ? 378 : 238) * dialog.u
                        height: 78 * dialog.u
                        focused: dialog.visible && modelData === dialog.info.focus
                        fill: focused ? Theme.accent : Theme.raised2
                        Text {
                            anchors.centerIn: parent
                            text: dialog.info[parent.modelData] || ""
                            textFormat: Text.PlainText
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 29 * dialog.u
                            color: parent.labelColor
                        }
                    }
                }
            }
        }
    }
}
