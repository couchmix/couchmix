// A game's Options menu (Options on its tile): a raised panel beside the
// tile, 560 px wide, its rows 84 px. The focused row enlarges.
import QtQuick

ModalPanel {
    id: menu
    property var items: []
    property int current: 0

    width: 560 * u
    height: actions.height + 2 * padding

    Column {
        id: actions
        x: menu.padding
        y: menu.padding
        width: menu.width - 2 * menu.padding
        spacing: 10 * menu.u

        Repeater {
            model: menu.items
            delegate: Ringed {
                id: row
                required property int index
                required property string modelData
                focused: index === menu.current
                objectName: "optionRow"
                width: actions.width
                height: 84 * menu.u

                fill: focused ? Theme.accent : "transparent"
                Text {
                    objectName: "optionLabel"
                    x: 31 * menu.u
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width - 62 * menu.u
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: row.modelData
                    color: parent.labelColor
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 30 * menu.u
                }
            }
        }

        Text {
            objectName: "optionNote"
            visible: text !== ""
            width: actions.width
            topPadding: 12 * menu.u
            text: backend.options.note || ""
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 25 * menu.u
        }
    }
}
