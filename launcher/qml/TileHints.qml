// Bottom controller hint bar for Home shelves and Library tiles.
import QtQuick

Item {
    id: bar
    property var hint: ({})
    property string actionObjectName: ""
    readonly property real u: root.u
    height: 44 * u

    Glyph { id: confirm; label: bar.hint.button || "" }
    Text {
        objectName: bar.actionObjectName
        anchors.left: confirm.right
        anchors.leftMargin: 14 * bar.u
        anchors.right: secondary.left
        anchors.rightMargin: 36 * bar.u
        anchors.verticalCenter: parent.verticalCenter
        textFormat: Text.PlainText
        text: bar.hint.label || ""
        elide: Text.ElideRight
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 32 * bar.u
    }
    Row {
        id: secondary
        anchors.right: parent.right
        spacing: 36 * bar.u
        Row {
            visible: !!bar.hint.close
            spacing: 14 * bar.u
            Glyph { label: bar.hint.close || "" }
            Text {
                textFormat: Text.PlainText
                text: "Close"
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * bar.u
            }
        }
        Row {
            visible: !!bar.hint.info
            spacing: 14 * bar.u
            Glyph { label: bar.hint.info || "" }
            Text {
                textFormat: Text.PlainText
                text: "Game info"
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * bar.u
            }
        }
    }
}
