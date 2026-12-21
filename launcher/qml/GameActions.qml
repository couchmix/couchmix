import QtQuick

// The order and focus come from Console, including while a game's actions change.
Item {
    id: list
    required property var info
    readonly property real u: root.u
    readonly property var actions: info.actions || []
    readonly property var commands: info.commands || []
    readonly property bool overview: !info.details
    readonly property real gap: (overview ? 24 : 8) * u
    readonly property int rows: Math.ceil(actions.length / 2)
    readonly property real mainHeight: (rows > 1 ? 82 : 96) * u
    implicitHeight: rows * mainHeight + Math.max(0, rows - 1) * gap
    // At least 60 px per action, even with every storage control and a
    // multi-line warning. Leave the next action in view as focus moves.
    readonly property int capacity: overview ? actions.length : Math.max(1, Math.floor((height + gap) / (60 * u + gap)))
    readonly property int current: info.focus || 0
    readonly property int first: Math.max(0, Math.min(actions.length - capacity,
        current - Math.floor(capacity / 2)))
    readonly property int count: Math.min(capacity, actions.length)
    readonly property real rowH: overview ? mainHeight : Math.min(80 * u, (height + gap) / Math.max(1, count) - gap)
    readonly property string refresh: "M20 10a8 8 0 0 0-14-3l-2 3M4 5v5h5M4 14a8 8 0 0 0 14 3l2-3M20 19v-5h-5"
    readonly property string erase: "M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14M10 11v6M14 11v6"
    readonly property var icons: ({
        play: "M6 4.8a.8.8 0 0 1 1.2-.7l12.3 7.2a.8.8 0 0 1 0 1.4L7.2 19.9A.8.8 0 0 1 6 19.2z",
        resume: "M4 5l11 7-11 7zM19 5v14",
        details: "M4 6h16M4 12h16M4 18h16M8 4v4M16 10v4M10 16v4",
        support: "M12 20S2.5 14.2 2.5 8.7a5 5 0 0 1 9.5-2.2 5 5 0 0 1 9.5 2.2C21.5 14.2 12 20 12 20z",
        set_internet: "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18zM3 12h18M12 3C7 8 7 16 12 21 17 16 17 8 12 3",
        set_performance_mode: "M13 2L4 14h7l-1 8 9-12h-7z",
        channel: "M5 4v11M5 15a3 3 0 1 1 0 6a3 3 0 1 1 0-6zM18 3a3 3 0 1 1 0 6a3 3 0 1 1 0-6zM8 18c6 0 10-3 10-9",
        version: "M3 10V4h6M3 10a9 9 0 1 1 1 7M12 7v5l3 2",
        remove: "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18zM8 12h8",
        content: "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18zM12 11v5M12 7.5v.1",
        itch_buy: "M3 4h3l2 11h10l3-8H7M10 19h.1M17 19h.1",
        itch_connect: "M10 13a4 4 0 0 0 6 0l4-4a4 4 0 0 0-6-6l-2 2M14 11a4 4 0 0 0-6 0l-4 4a4 4 0 0 0 6 6l2-2",
        players: Theme.icons.pad, check_update: refresh, itch_reload: refresh, itch_recheck: refresh,
        download: Theme.icons.busy, update: Theme.icons.busy, itch_update: Theme.icons.busy,
        itch_demo: Theme.icons.busy, itch_install: Theme.icons.busy,
        clear_save: erase, clear_shared_save: erase, clear_data: erase
    })

    Rectangle {
        visible: list.count < list.actions.length
        x: list.width + 44 * list.u
        width: 6 * list.u
        height: list.height
        radius: width / 2
        color: Theme.raised2
        Rectangle {
            readonly property real unit: list.height / Math.max(1, list.actions.length)
            y: list.first * unit
            width: parent.width
            height: list.count * unit
            radius: width / 2
            color: Theme.muted
        }
    }

    Repeater {
        model: list.actions.length
        delegate: Ringed {
            id: button
            required property int index
            readonly property string command: list.commands[index] || ""
            objectName: "pageButton"
            width: list.overview ? (list.width - list.gap) / 2 : list.width
            height: list.rowH
            visible: index >= list.first && index < list.first + list.count
            x: list.overview ? (index % 2) * (width + list.gap) : 0
            y: (list.overview ? Math.floor(index / 2) : index - list.first) * (height + list.gap)
            radius: (list.overview ? 24 : 18) * list.u
            focusOriginX: list.overview ? width / 2 : 78 * list.u
            focused: index === list.current && !root.modalOpen
            fill: focused ? Theme.accent : list.overview && index < 2 ? Theme.raised2 : "transparent"
            Accessible.role: Accessible.Button
            Accessible.name: label.text
            Accessible.focused: focused

            Icon {
                x: list.overview ? (parent.width - label.contentWidth - 52 * list.u) / 2 : 24 * list.u
                anchors.verticalCenter: parent.verticalCenter
                width: (list.overview ? 38 : 34) * list.u
                height: width
                path: list.icons[button.command] || Theme.icons.chevron
                color: button.focused || list.overview ? button.labelColor : Theme.muted
                stroke: 1.9
            }
            Text {
                id: label
                objectName: "pageActionLabel"
                x: list.overview ? 67 * list.u : button.focusOriginX
                width: parent.width - (list.overview ? 82 : 98) * list.u
                height: parent.height
                verticalAlignment: Text.AlignVCenter
                textFormat: Text.PlainText
                text: list.actions[button.index] || ""
                color: button.labelColor
                font.family: Theme.sans
                font.weight: button.index === 0 ? Theme.bold : Theme.semibold
                font.pixelSize: (list.overview && button.index < 2 ? 36 : 30) * list.u
                wrapMode: list.overview ? Text.WordWrap : Text.NoWrap
                horizontalAlignment: list.overview ? Text.AlignHCenter : Text.AlignLeft
                maximumLineCount: list.overview ? 2 : 1
                fontSizeMode: Text.Fit
                minimumPixelSize: 22 * list.u
                elide: Text.ElideRight
            }
        }
    }
}
