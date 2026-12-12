// Controller shortcut. Draw symbols that Figtree does not include.
import QtQuick

Rectangle {
    id: glyph
    property string label
    readonly property var drawn: ({"○": "circle", "≡": "menu"})
    readonly property real u: root.u

    height: 44 * u
    width: Math.max(height, name.implicitWidth + 20 * u)
    radius: height / 2
    color: Theme.text

    Text {
        id: name
        anchors.centerIn: parent
        visible: glyph.drawn[glyph.label] === undefined
        textFormat: Text.PlainText
        text: glyph.label
        color: Theme.ground
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 24 * glyph.u
    }

    Icon {
        anchors.centerIn: parent
        visible: glyph.drawn[glyph.label] !== undefined
        width: 26 * glyph.u
        height: width
        path: visible ? Theme.icons[glyph.drawn[glyph.label]] : ""
        color: Theme.ground
        stroke: 2.6
    }
}
