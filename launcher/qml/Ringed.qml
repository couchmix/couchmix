// Shared focus treatment for buttons and selectable rows.
import QtQuick

Item {
    id: box
    property bool focused
    property color fill: "transparent"
    property real fillPaddingY: 0
    readonly property color labelColor: focused ? Theme.accentInk : Theme.text
    property real radius: 18 * root.u
    property real focusOriginX: width / 2
    readonly property real u: root.u
    z: focused ? 2 : 0

    transform: FocusLift { item: box; selected: box.focused; origin.x: box.focusOriginX }

    Rectangle {
        objectName: "ringFill"
        anchors.fill: parent
        anchors.topMargin: -box.fillPaddingY
        anchors.bottomMargin: -box.fillPaddingY
        visible: box.focused || box.fill.a > 0
        radius: box.radius
        color: box.fill
    }
}
