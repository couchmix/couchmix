// Controller-only modal. The PIN delegate receives a count and a fixed legend.
// In discreet mode every key stays still and unhighlighted.
import QtQuick

Item {
    id: pane
    readonly property var info: backend.parentPanel
    readonly property bool pin: info.pin === true
    readonly property bool keypad: info.keypad === true
    readonly property real u: root.u

    component Label: Text {
        textFormat: Text.PlainText
        font.family: Theme.sans
        font.pixelSize: 30 * pane.u
        font.weight: Theme.medium
        color: Theme.text
        elide: Text.ElideRight
        maximumLineCount: 1
    }

    ModalBackdrop {}

    ModalPanel {
        id: panel
        objectName: "parentPanel"
        anchors.centerIn: parent
        width: (pane.pin ? 1260 : 1712) * pane.u
        height: 924 * pane.u
        readonly property real available: width - 2 * padding

        Label {
            objectName: "parentTitle"
            x: panel.padding
            y: panel.padding
            width: panel.available
            horizontalAlignment: pane.pin ? Text.AlignHCenter : Text.AlignLeft
            text: pane.info.title || ""
            font.pixelSize: 46 * pane.u
            font.weight: Theme.bold
        }
        Label {
            visible: (pane.info.count || 0) > 6
            anchors.right: parent.right
            anchors.rightMargin: panel.padding
            y: panel.padding + 14 * pane.u
            color: Theme.muted
            text: pane.info.position + " of " + pane.info.count
        }
        SettingNote {
            objectName: "parentNote"
            x: panel.padding
            y: 118 * pane.u
            width: pane.pin ? panel.available : balancedWidth(panel.available)
            text: pane.info.note || ""
            horizontalAlignment: pane.pin ? Text.AlignHCenter : Text.AlignLeft
            font.pixelSize: (pane.pin ? 30 : 28) * pane.u
            lineHeight: 38 * pane.u
            maximumLineCount: 3
            elide: Text.ElideRight
        }

        Item {
            visible: pane.pin
            anchors.fill: parent
            Label {
                objectName: "pinMask"
                anchors.horizontalCenter: parent.horizontalCenter
                y: 208 * pane.u
                text: pane.info.mask || ""
                font.pixelSize: 46 * pane.u
                font.letterSpacing: 8 * pane.u
                color: Theme.accent
            }
            Grid {
                id: legend
                anchors.centerIn: parent
                anchors.verticalCenterOffset: 66 * pane.u
                columns: pane.keypad ? 3 : 5
                spacing: 16 * pane.u
                Repeater {
                    model: pane.info.buttons || []
                    delegate: Rectangle {
                        required property int index
                        required property string modelData
                        readonly property bool here: pane.keypad && pane.info.focus === index
                        objectName: "pinButton"
                        width: 188 * pane.u
                        height: (pane.keypad ? 86 : 142) * pane.u
                        radius: 18 * pane.u
                        color: here ? Theme.accent : Theme.raised
                        border.width: here ? 4 * pane.u : 0
                        border.color: Theme.accent
                        Column {
                            anchors.centerIn: parent
                            spacing: 8 * pane.u
                            Label {
                                anchors.horizontalCenter: parent.horizontalCenter
                                text: parent.parent.modelData
                                font.pixelSize: 36 * pane.u
                                font.weight: Theme.bold
                                color: parent.parent.here ? Theme.accentInk : Theme.text
                            }
                            Label {
                                visible: !pane.keypad
                                anchors.horizontalCenter: parent.horizontalCenter
                                text: (parent.parent.index + 1) % 10
                                font.pixelSize: 38 * pane.u
                                font.weight: Theme.semibold
                            }
                        }
                    }
                }
            }
        }

        Column {
            visible: !pane.pin
            x: panel.padding
            y: 244 * pane.u
            width: 838 * pane.u
            spacing: 8 * pane.u
            Repeater {
                model: pane.info.rows || []
                delegate: Ringed {
                    id: row
                    required property var modelData
                    required property int index
                    objectName: "parentRow"
                    width: parent.width
                    height: 82 * pane.u
                    focused: pane.info.focus === index
                    fill: focused ? Theme.accent : Theme.raised
                    Column {
                        anchors.verticalCenter: parent.verticalCenter
                        x: 24 * pane.u
                        width: parent.width - 2 * x
                        Label {
                            width: parent.width
                            color: row.labelColor
                            text: row.modelData.name
                            font.weight: Theme.semibold
                        }
                        Label {
                            width: parent.width
                            color: row.focused ? Theme.accentInk : Theme.muted
                            text: row.modelData.detail
                            font.pixelSize: 24 * pane.u
                            minimumPixelSize: 16 * pane.u
                            fontSizeMode: Text.HorizontalFit
                        }
                    }
                }
            }
        }
        Column {
            id: notes
            visible: pane.info.count > 0
            x: panel.padding + 908 * pane.u
            y: 248 * pane.u
            width: panel.width - panel.padding - x
            spacing: 10 * pane.u
            Label {
                width: notes.width
                text: pane.info.heading || ""
                font.weight: Theme.bold
                font.pixelSize: 34 * pane.u
            }
            Repeater {
                model: pane.info.lines || []
                delegate: Label {
                    required property string modelData
                    width: notes.width
                    text: modelData
                    font.weight: ["Content", "Interactive features", "Previously reported"].includes(text)
                                 ? Theme.bold : Theme.medium
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    font.pixelSize: 28 * pane.u
                }
            }
        }
        Label {
            objectName: "parentMessage"
            y: pane.info.count === 0 ? (panel.height - height) / 2 : 782 * pane.u
            x: panel.padding
            width: panel.available
            text: pane.info.message || ""
            color: pane.info.warning ? Theme.coral : Theme.muted
            horizontalAlignment: Text.AlignHCenter
        }
        Label {
            objectName: "parentHints"
            x: panel.padding
            y: 846 * pane.u
            width: panel.available
            text: pane.info.help || ""
            font.weight: Theme.semibold
            minimumPixelSize: 20 * pane.u
            fontSizeMode: Text.HorizontalFit
            horizontalAlignment: Text.AlignHCenter
        }
    }
}
