// A Wi-Fi network's password: the network's name, the password field with
// its Show/Hide eye toggle in the right rail, a status/error note, and the
// shared OnScreenKeyboard (letters + #+= symbols layer).
import QtQuick

Fader {
    id: pw

    readonly property real u: root.u
    readonly property real edge: surface.contentInset
    readonly property var info: backend.wifipass

    function toneColor(t) {
        return t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    WidePane {
        id: surface
        contentBottom: keys.y + keys.height
    }

    PaneHeading {
        pane: surface
        objectName: "passTitle"
        elide: Text.ElideRight
        text: pw.info.title || ""
    }
    Text {
        visible: !note.visible
        x: pw.edge
        y: 222 * pw.u
        textFormat: Text.PlainText
        text: pw.info.line || ""
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * pw.u
    }

    // Replaces the subtitle line above the field when an error is shown.
    Item {
        id: note
        objectName: "passNote"
        readonly property bool bad: pw.info.tone === "bad"
        x: pw.edge
        y: 222 * pw.u
        width: pw.width - 2 * pw.edge
        height: 34 * pw.u
        visible: (pw.info.note || "") !== ""

        Icon {
            visible: note.bad
            anchors.verticalCenter: parent.verticalCenter
            width: 28 * pw.u
            height: width
            path: note.bad ? Theme.icons.bad : ""
            color: Theme.coral
            stroke: 2.4
        }
        Text {
            x: note.bad ? 40 * pw.u : 0
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - x
            textFormat: Text.PlainText
            text: pw.info.note || ""
            color: pw.toneColor(pw.info.tone)
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * pw.u
            elide: Text.ElideRight
        }
    }

    // Password input field aligned with the 10-column typing core.
    Rectangle {
        id: field
        readonly property bool selected: pw.info.fieldFocused === true
        transform: FocusLift { item: field; selected: field.selected }
        objectName: "passField"
        x: pw.edge
        y: 276 * pw.u
        width: keys.coreWidth
        height: 96 * pw.u
        radius: 18 * pw.u
        color: selected ? Theme.accent : Theme.raised
        border.width: selected ? 0 : Math.max(1, Math.round(pw.u))
        border.color: Theme.keyBorder

        TextMetrics {
            id: before
            font: fieldText.font
            text: pw.info.before || ""
        }
        Item {
            id: inside
            anchors.fill: parent
            anchors.leftMargin: 31 * pw.u
            anchors.rightMargin: 31 * pw.u
            clip: true
            readonly property real shift: Math.max(0, before.advanceWidth - width + 8 * pw.u)
            Text {
                id: fieldText
                objectName: "passText"
                x: -inside.shift
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: pw.info.text || ""
                color: field.selected ? Theme.accentInk : Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 36 * pw.u
            }
            Rectangle {
                objectName: "caret"
                x: before.advanceWidth - inside.shift
                anchors.verticalCenter: parent.verticalCenter
                width: 3 * pw.u
                height: 48 * pw.u
                color: field.selected ? Theme.accentInk : Theme.text
            }
        }
    }

    // Show/Hide eye toggle aligned with the 2-column right action rail.
    Rectangle {
        id: showBtn
        readonly property bool selected: pw.info.showFocused === true
        readonly property bool revealed: pw.info.hidden === false
        transform: FocusLift { item: showBtn; selected: showBtn.selected }
        objectName: "passShow"
        x: pw.edge + keys.railX
        y: field.y
        width: keys.railWidth
        height: field.height
        radius: 18 * pw.u
        color: selected ? Theme.accent : revealed ? Theme.text : Theme.keyAction
        border.width: selected || revealed ? 0 : Math.max(1, Math.round(pw.u))
        border.color: Theme.keyBorder

        Row {
            anchors.centerIn: parent
            spacing: 12 * pw.u
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                width: 30 * pw.u
                height: width
                path: showBtn.revealed ? Theme.icons.eyeOff : Theme.icons.eye
                color: showBtn.selected ? Theme.accentInk : showBtn.revealed ? Theme.ground : Theme.text
                stroke: 2.2
            }
            Text {
                objectName: "passShowLabel"
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: pw.info.show || "Show"
                color: showBtn.selected ? Theme.accentInk : showBtn.revealed ? Theme.ground : Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * pw.u
            }
        }
    }

    OnScreenKeyboard {
        id: keys
        objectName: "passKeys"
        x: pw.edge
        y: 400 * pw.u
        width: pw.width - 2 * pw.edge
        rows: 5
        model: pw.info.symbols === true ? backend.passSymbolsLayout : backend.passLayout
        focusRow: pw.info.row ?? -1
        focusCol: pw.info.col ?? 0
        shiftMode: pw.info.shiftMode || "off"
        hints: pw.info.hints || []
    }
}
