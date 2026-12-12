// Shared ortholinear on-screen keyboard: 10-column typing core + separated
// 2-column right-hand action rail, tactile character vs. modifier hierarchy,
// one-shot Shift / Caps Lock indicators, and a controller shortcut hint strip.
import QtQuick

Item {
    id: osk

    property var model: []
    property int rows: 5
    property int focusRow: -1
    property int focusCol: 0
    property bool keyboardFocused: true
    property string shiftMode: "off"
    property var hints: []
    property string doneLabel: ""
    property bool compact: false

    readonly property real u: root.u
    readonly property int railCol: 10
    property real gap: (compact ? 8 : 12) * u
    property real railGap: (compact ? 14 : 24) * u
    property real keyH: (compact ? 54 : 66) * u
    readonly property real colW: (width - 11 * gap - railGap) / 12
    readonly property real coreWidth: railCol * colW + (railCol - 1) * gap
    readonly property real railX: railCol * (colW + gap) + railGap
    readonly property real railWidth: 2 * colW + gap
    readonly property real gridHeight: rows * keyH + Math.max(0, rows - 1) * gap
    readonly property bool hasHints: !compact && hints && hints.length > 0
    readonly property real hintHeight: hasHints ? 50 * u : 0

    height: gridHeight + hintHeight

    Item {
        width: parent.width
        height: osk.gridHeight

        Repeater {
            model: osk.model
            delegate: Rectangle {
                id: key
                required property var modelData
                readonly property bool selected: osk.keyboardFocused
                                                 && modelData.row === osk.focusRow
                                                 && modelData.col === osk.focusCol
                transform: FocusLift { item: key; selected: key.selected }
                readonly property bool done: modelData.action === "done"
                readonly property bool isShift: modelData.action === "shift"
                readonly property bool caps: isShift && osk.shiftMode === "lock"
                readonly property bool lit: isShift && osk.shiftMode !== "off"
                readonly property bool actionKey: modelData.kind === "action" || modelData.kind === "shortcut"
                readonly property string iconName: isShift ? "shift" : (modelData.icon || "")
                readonly property bool hasIcon: iconName !== ""
                readonly property string caption: done && osk.doneLabel ? osk.doneLabel
                                                  : (osk.shiftMode !== "off" ? modelData.upper : modelData.label)
                readonly property bool word: caption.length > 1
                readonly property bool inRail: modelData.col >= osk.railCol
                readonly property int rspan: modelData.rowspan || 1

                objectName: "key"
                z: selected ? 2 : 0
                x: modelData.col * (osk.colW + osk.gap) + (inRail ? osk.railGap : 0)
                y: modelData.row * (osk.keyH + osk.gap)
                width: modelData.span * osk.colW + (modelData.span - 1) * osk.gap
                height: rspan * osk.keyH + (rspan - 1) * osk.gap
                radius: (osk.compact ? 11 : 14) * osk.u
                color: selected ? Theme.accent
                       : done ? Theme.text
                       : lit ? Theme.text
                       : actionKey ? Theme.keyAction
                       : Theme.keyChar
                border.width: selected || done || lit ? 0 : Math.max(1, Math.round(osk.u))
                border.color: Theme.keyBorder

                Icon {
                    visible: key.hasIcon
                    anchors.centerIn: parent
                    anchors.verticalCenterOffset: key.caps ? -4 * osk.u : 0
                    width: (osk.compact ? 24 : key.iconName === "backspace" ? (key.rspan > 1 ? 42 : 36) : 30) * osk.u
                    height: width
                    path: visible ? (Theme.icons[key.iconName] || "") : ""
                    color: key.selected ? Theme.accentInk
                           : key.done ? Theme.ground
                           : key.lit ? Theme.ground
                           : Theme.text
                    stroke: 2.2
                }

                // Accent pill underneath the Shift icon when Caps Lock is active.
                Rectangle {
                    visible: key.caps
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: (osk.compact ? 7 : 9) * osk.u
                    width: (osk.compact ? 20 : 26) * osk.u
                    height: (osk.compact ? 3.5 : 4) * osk.u
                    radius: height / 2
                    color: key.selected ? Theme.accentInk : Theme.accent
                }

                Text {
                    visible: !key.hasIcon
                    anchors.centerIn: parent
                    width: parent.width - (osk.compact ? 10 : 16) * osk.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: key.caption
                    color: key.selected ? Theme.accentInk
                           : key.done ? Theme.ground
                           : key.lit ? Theme.ground
                           : Theme.text
                    font.family: Theme.sans
                    font.weight: key.done ? Theme.bold : Theme.semibold
                    font.pixelSize: (osk.compact
                                     ? (key.word ? 21 : 25)
                                     : (key.done ? 30 : key.word ? 26 : 34)) * osk.u
                }
            }
        }
    }

    // Subtle controller shortcut hint strip below the keyboard.
    Row {
        objectName: "kbHints"
        visible: osk.hasHints
        anchors.horizontalCenter: parent.horizontalCenter
        y: osk.gridHeight + 18 * osk.u
        height: 32 * osk.u
        spacing: 34 * osk.u

        Repeater {
            model: osk.hasHints ? osk.hints : []
            delegate: Row {
                required property var modelData
                anchors.verticalCenter: parent.verticalCenter
                spacing: 10 * osk.u

                Row {
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 6 * osk.u
                    Repeater {
                        model: modelData.keys || []
                        delegate: Rectangle {
                            required property string modelData
                            anchors.verticalCenter: parent.verticalCenter
                            height: 28 * osk.u
                            width: Math.max(28 * osk.u, badgeText.implicitWidth + 16 * osk.u)
                            radius: 8 * osk.u
                            color: Theme.keyAction
                            border.width: Math.max(1, Math.round(osk.u))
                            border.color: Theme.keyBorder
                            Text {
                                id: badgeText
                                anchors.centerIn: parent
                                textFormat: Text.PlainText
                                text: parent.modelData
                                color: Theme.text
                                font.family: Theme.sans
                                font.weight: Theme.bold
                                font.pixelSize: 18 * osk.u
                            }
                        }
                    }
                }

                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: modelData.label || ""
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 22 * osk.u
                }
            }
        }
    }
}
