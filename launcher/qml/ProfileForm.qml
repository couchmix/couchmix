// Name keyboard, avatar chooser and profile actions. Controller navigation lives in profiles.py.
import QtQuick

Fader {
    id: form

    readonly property real u: root.u
    readonly property real edge: surface.contentInset
    readonly property var f: backend.pform

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    WidePane {
        id: surface
        objectName: "profileFormPane"
        contentBottom: form.f.area === "avatars" ? avatarGrid.y + avatarGrid.height : keys.y + keys.height
    }

    PaneHeading {
        pane: surface
        text: form.f.area === "avatars" ? "Choose avatar" : form.f.title || ""
    }
    Item {
        anchors.fill: parent
        visible: form.f.area !== "avatars"
        Text {
            visible: !note.visible
            x: form.edge
            y: 222 * form.u
            textFormat: Text.PlainText
            text: form.f.line || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * form.u
        }

        // Replaces the subtitle line above the field when an error or status is shown.
        Item {
            id: note
            objectName: "profileNote"
            readonly property bool bad: form.f.tone === "bad"
            x: form.edge
            y: 222 * form.u
            width: form.width - 2 * form.edge
            height: 34 * form.u
            visible: (form.f.note || "") !== ""

            Icon {
                visible: note.bad
                anchors.verticalCenter: parent.verticalCenter
                width: 28 * form.u
                height: width
                path: note.bad ? Theme.icons.bad : ""
                color: Theme.coral
                stroke: 2.4
            }
            Text {
                x: note.bad ? 40 * form.u : 0
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - x
                textFormat: Text.PlainText
                text: form.f.note || ""
                color: form.toneColor(form.f.tone)
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * form.u
                elide: Text.ElideRight
            }
        }

        Rectangle {
            id: field
            readonly property bool selected: form.f.area === "field"
            transform: FocusLift { item: field; selected: field.selected }
            objectName: "profileField"
            x: form.edge
            y: 276 * form.u
            width: keys.coreWidth
            height: 96 * form.u
            radius: 18 * form.u
            color: selected ? Theme.accent : Theme.raised
            border.width: selected ? 0 : Math.max(1, Math.round(form.u))
            border.color: Theme.keyBorder

            TextMetrics {
                id: before
                font: nameText.font
                text: form.f.before || ""
            }
            Text {
                id: nameText
                x: 31 * form.u
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: form.f.text || ""
                color: field.selected ? Theme.accentInk : Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 36 * form.u
            }
            Rectangle {
                objectName: "caret"
                x: nameText.x + before.advanceWidth
                anchors.verticalCenter: parent.verticalCenter
                width: 3 * form.u
                height: 48 * form.u
                color: field.selected ? Theme.accentInk : Theme.text
            }
        }

        // Avatar button aligned with the 2-column right action rail.
        Rectangle {
            id: chooseAvatar
            objectName: "profileActions"
            readonly property bool selected: form.f.area === "avatar"
            transform: FocusLift { item: chooseAvatar; selected: chooseAvatar.selected }
            x: form.edge + keys.railX
            y: field.y
            width: keys.railWidth
            height: field.height
            radius: 18 * form.u
            color: selected ? Theme.accent : Theme.keyAction
            border.width: selected ? 0 : Math.max(1, Math.round(form.u))
            border.color: Theme.keyBorder

            Row {
                anchors.centerIn: parent
                spacing: 14 * form.u

                Avatar {
                    objectName: "profilePreview"
                    anchors.verticalCenter: parent.verticalCenter
                    width: 64 * form.u
                    art: (form.f.avatar || {}).art || ""
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: "Avatar"
                    color: chooseAvatar.selected ? Theme.accentInk : Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * form.u
                }
            }
        }

        OnScreenKeyboard {
            id: keys
            objectName: "profileKeys"
            x: form.edge
            y: 400 * form.u
            width: form.width - 2 * form.edge
            rows: 5
            model: backend.nameLayout
            keyboardFocused: form.f.area === "keys"
            focusRow: form.f.row ?? -1
            focusCol: form.f.col ?? 0
            shiftMode: form.f.shiftMode || "off"
            hints: form.f.hints || []
        }
    }

    Grid {
        id: avatarGrid
        objectName: "avatarGrid"
        x: form.edge
        y: surface.contentTop + 96 * form.u
        columns: form.f.avatarColumns || 8
        readonly property real portraitSize: 102 * form.u
        columnSpacing: (form.width - 2 * x - columns * portraitSize) / Math.max(1, columns - 1)
        rowSpacing: 64 * form.u
        Repeater {
            model: form.f.avatars || []
            delegate: Item {
                id: choice
                required property int index
                required property string modelData
                readonly property bool current: index === form.f.avatarCursor
                Accessible.role: Accessible.RadioButton
                Accessible.name: modelData
                Accessible.focused: current
                Accessible.checked: (form.f.avatar || {}).art === modelData
                width: avatarGrid.portraitSize
                height: width

                Avatar {
                    id: avatar
                    anchors.centerIn: parent
                    width: parent.width
                    focused: choice.current
                    transform: FocusLift { item: avatar; selected: avatar.focused; gain: 0.18 }
                    art: choice.modelData
                }
            }
        }
    }
}
