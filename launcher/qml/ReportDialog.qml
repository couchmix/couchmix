// Reports are queued by the console. The phone step is optional.
import QtQuick

Item {
    id: dialog
    readonly property real u: root.u
    readonly property var info: backend.dialog.kind === "report" ? backend.dialog : ({})
    readonly property bool hasCode: (info.qr || {}).size > 0

    ModalBackdrop {}

    component Copy: Text {
        width: parent.width
        visible: text !== ""
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 32 * dialog.u
    }

    ModalPanel {
        id: panel
        objectName: "reportPanel"
        anchors.centerIn: parent
        width: (dialog.hasCode ? 1560 : 1100) * dialog.u
        height: Math.max(dialog.hasCode ? code.height : 0, words.height) + 2 * padding

        QrCode {
            id: code
            objectName: "reportQr"
            x: panel.padding
            anchors.verticalCenter: parent.verticalCenter
            width: 540 * dialog.u
            height: width
            qrData: dialog.info.qr || ({})
        }

        Column {
            id: words
            x: panel.padding + (dialog.hasCode ? code.width + 60 * dialog.u : 0)
            width: panel.width - x - panel.padding
            anchors.verticalCenter: parent.verticalCenter
            spacing: 20 * dialog.u

            Copy {
                text: "Issue report"
                color: Theme.accent
                font.weight: Theme.semibold
                font.pixelSize: 28 * dialog.u
            }

            Copy {
                objectName: "reportTitle"
                text: dialog.info.title || ""
                // Text.Wrap breaks long words too. Bound unusually tall glyphs or names.
                maximumLineCount: 8
                elide: Text.ElideRight
                font.weight: Theme.bold
                font.pixelSize: (text.length > 100 ? 34 : 48) * dialog.u
            }

            Copy {
                objectName: "reportBody"
                text: dialog.info.body || ""
            }

            Copy {
                objectName: "reportDetail"
                text: dialog.info.detail || ""
                color: Theme.muted
                font.pixelSize: 28 * dialog.u
            }

            Item { visible: actions.visible; width: 1; height: 8 * dialog.u }
            Row {
                id: actions
                visible: (dialog.info.buttons || []).length > 0
                spacing: 20 * dialog.u
                Repeater {
                    model: dialog.info.buttons || []
                    delegate: Ringed {
                        id: button
                        required property var modelData
                        objectName: "reportButton"
                        width: (modelData.shortcut ? 350 : 290) * dialog.u
                        height: 82 * dialog.u
                        focused: dialog.visible && modelData.key === dialog.info.focus
                        fill: focused ? Theme.accent : Theme.raised2
                        Row {
                            anchors.centerIn: parent
                            spacing: 16 * dialog.u
                            Glyph {
                                anchors.verticalCenter: parent.verticalCenter
                                visible: label !== ""
                                label: button.modelData.shortcut
                            }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                text: button.modelData.label
                                textFormat: Text.PlainText
                                color: button.labelColor
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 30 * dialog.u
                            }
                        }
                    }
                }
            }
        }
    }
}
