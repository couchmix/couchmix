// The console power button opens this menu over home or over the game it
// paused. Restart, Shut down or Cancel (where focus starts), with a
// confirm (Dialog.qml) after the first two. Drawn over the ground's scrim
// as a raised panel with 84 px rows, the focused one enlarged, centered
// under its title. The full-screen status also covers console updates.
import QtQuick

Item {
    id: pwr
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.powerScreen
    readonly property bool menu: info.menu === true
    readonly property bool going: info.going === true
    readonly property var items: info.items || []

    visible: shown && (menu || going)

    ModalBackdrop {
        visible: pwr.menu
    }

    ModalPanel {
        id: panel
        objectName: "powerMenu"
        visible: pwr.menu
        anchors.centerIn: parent
        width: 560 * pwr.u
        height: rows.y + rows.height + padding

        Text {
            objectName: "powerTitle"
            x: panel.padding + 31 * pwr.u
            y: panel.padding + 42 * pwr.u - height / 2
            textFormat: Text.PlainText
            text: pwr.info.title || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 36 * pwr.u
        }

        Column {
            id: rows
            x: panel.padding
            y: panel.padding + 84 * pwr.u
            width: panel.width - 2 * panel.padding
            spacing: 10 * pwr.u
            Repeater {
                model: pwr.items
                delegate: Ringed {
                    required property int index
                    required property string modelData
                    objectName: "powerRow"
                    width: rows.width
                    height: 84 * pwr.u
                    focused: index === (pwr.info.focus || 0)
                    fill: focused ? Theme.accent : "transparent"
                    Text {
                        x: 31 * pwr.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * pwr.u
                    }
                }
            }
        }
    }

    Rectangle {
        objectName: "powerGoing"
        anchors.fill: parent
        visible: pwr.going
        color: root.updating ? "transparent" : Theme.ground

        Column {
            anchors.centerIn: parent
            spacing: 24 * pwr.u
            Loader {
                anchors.horizontalCenter: parent.horizontalCenter
                active: root.updating
                visible: active
                sourceComponent: UpdateIndicator {
                    progress: pwr.info.progress ?? -1
                    Accessible.role: Accessible.ProgressBar
                    Accessible.name: pwr.info.title || ""
                    Accessible.description: pwr.info.detail || ""
                }
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                textFormat: Text.PlainText
                text: pwr.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * pwr.u
                font.letterSpacing: -0.64 * pwr.u
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                visible: text !== ""
                textFormat: Text.PlainText
                text: pwr.info.detail || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * pwr.u
            }
        }
    }
}
