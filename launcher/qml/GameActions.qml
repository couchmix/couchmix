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
    readonly property real primaryHeight: (rows > 1 ? 84 : 96) * u
    readonly property real secondaryHeight: 68 * u
    readonly property real primaryGap: 20 * u
    readonly property real secondaryGap: 8 * u
    readonly property int secondaryRows: Math.max(0, rows - 1)
    implicitHeight: rows === 0 ? 0
        : rows === 1 ? primaryHeight
        : primaryHeight + primaryGap + secondaryRows * secondaryHeight + (secondaryRows - 1) * secondaryGap
    // At least 60 px per action, even with every storage control and a
    // multi-line warning. Leave the next action in view as focus moves.
    readonly property int capacity: overview ? actions.length : Math.max(1, Math.floor((height + gap) / (60 * u + gap)))
    readonly property int current: info.focus || 0
    readonly property int first: Math.max(0, Math.min(actions.length - capacity,
        current - Math.floor(capacity / 2)))
    readonly property int count: Math.min(capacity, actions.length)
    readonly property real rowH: overview ? primaryHeight : Math.min(80 * u, (height + gap) / Math.max(1, count) - gap)
    readonly property string refresh: "M20 10a8 8 0 0 0-14-3l-2 3M4 5v5h5M4 14a8 8 0 0 0 14 3l2-3M20 19v-5h-5"
    readonly property string erase: "M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14M10 11v6M14 11v6"
    readonly property var icons: ({
        play: "M6 4.8a.8.8 0 0 1 1.2-.7l12.3 7.2a.8.8 0 0 1 0 1.4L7.2 19.9A.8.8 0 0 1 6 19.2z",
        resume: "M4 5l11 7-11 7zM19 5v14",
        close: "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18zM9 9l6 6M15 9l-6 6",
        allow: "M12 3l7 3v5c0 4.5-3 8.3-7 10-4-1.7-7-5.5-7-10V6l7-3zM9 12l2 2 4-4",
        report: Theme.icons.bad,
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
            readonly property bool primary: list.overview && index < 2
            readonly property bool secondary: list.overview && index >= 2
            readonly property int gridRow: Math.floor(index / 2)
            objectName: "pageButton"
            width: list.overview ? (list.width - list.gap) / 2 : list.width
            height: primary ? list.primaryHeight : secondary ? list.secondaryHeight : list.rowH
            visible: index >= list.first && index < list.first + list.count
            x: list.overview ? (index % 2) * (width + list.gap) : 0
            y: !list.overview ? (index - list.first) * (list.rowH + list.gap)
               : primary ? 0
               : list.primaryHeight + list.primaryGap + (gridRow - 1) * (list.secondaryHeight + list.secondaryGap)
            radius: (primary ? 24 : 18) * list.u
            focusOriginX: primary ? width / 2 : secondary ? 72 * list.u : 78 * list.u
            focused: index === list.current && !root.modalOpen
            fill: focused ? Theme.accent : primary ? Theme.raised2 : "transparent"
            Accessible.role: Accessible.Button
            Accessible.name: label.text
            Accessible.focused: focused

            Icon {
                x: button.primary ? (parent.width - label.contentWidth - 52 * list.u) / 2 : 24 * list.u
                anchors.verticalCenter: parent.verticalCenter
                width: (button.primary ? 38 : button.secondary ? 32 : 34) * list.u
                height: width
                path: list.icons[button.command] || Theme.icons.chevron
                color: button.focused || button.primary ? button.labelColor : Theme.muted
                stroke: 1.9
            }
            Text {
                id: label
                objectName: "pageActionLabel"
                x: button.primary ? 67 * list.u : button.focusOriginX
                width: parent.width - (button.primary ? 82 : button.secondary ? 92 : 98) * list.u
                height: parent.height
                verticalAlignment: Text.AlignVCenter
                textFormat: Text.PlainText
                text: list.actions[button.index] || ""
                color: button.focused || !button.secondary ? button.labelColor : Theme.muted
                font.family: Theme.sans
                font.weight: button.index === 0 ? Theme.bold : Theme.semibold
                font.pixelSize: (button.primary ? 36 : button.secondary ? 32 : 30) * list.u
                wrapMode: list.overview ? Text.WordWrap : Text.NoWrap
                horizontalAlignment: button.primary ? Text.AlignHCenter : Text.AlignLeft
                maximumLineCount: list.overview ? 2 : 1
                fontSizeMode: Text.Fit
                minimumPixelSize: 22 * list.u
                elide: Text.ElideRight
            }
        }
    }
}
