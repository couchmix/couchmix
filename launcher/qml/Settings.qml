// Settings: the sections at the left, 480 px wide, 84 px rows; the focused one's
// settings at the right, from 720 px, in groups under a muted label (TV
// mode, Appearance), each group's rows 2 px apart on the ground with its
// corners rounded. The focused section has its fill and, while the focus
// is on the sections, grows; once A takes it in among the settings,
// the focused row there grows. A tick marks what's chosen. All of it is
// the backend's (console.settings_view), fed by couchmix-system,
// couchmix-bt, couchmix-input and the supervisor.
import QtQuick

Fader {
    id: set

    readonly property real u: root.u
    readonly property var info: backend.settings
    readonly property var sections: info.sections || []
    readonly property var groups: info.groups || []
    readonly property bool pane: info.pane === true
    function ink(tone) {
        return tone === "coral" || tone === "bad" ? Theme.coral : Theme.text
    }
    function panelInk(tone, focused) {
        return focused ? Theme.accentInk : ink(tone)
    }


    SplitPane {
        id: panel
        contentTop: 208 * u
        leading: Column {
            id: sectionsColumn
            objectName: "setSections"
            width: parent.width
            spacing: 8 * set.u

            Repeater {
                model: set.sections.length
                delegate: Ringed {
                    required property int index
                    readonly property var item: set.sections[index] || ({})
                    readonly property bool here: index === (set.info.focus || 0)
                    objectName: "setSection"
                    focusOriginX: 20 * set.u
                    x: -focusOriginX
                    width: sectionsColumn.width + focusOriginX
                    height: Math.min(84 * set.u, (panel.availableContentHeight
                        - (set.sections.length - 1) * sectionsColumn.spacing) / Math.max(1, set.sections.length))
                    focused: set.active && !root.modalOpen && root.tabFocus === "" && here && !set.pane
                    fill: focused ? Theme.accent : here ? Theme.raised : "transparent"

                    Text {
                        id: sectionLabel
                        x: parent.focusOriginX - sectionMetrics.tightBoundingRect.x
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - x - 31 * set.u - (detail.visible ? detail.width + 20 * set.u : 0)
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: parent.item.label || ""
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * set.u
                        TextMetrics { id: sectionMetrics; font: sectionLabel.font; text: sectionLabel.text }
                    }
                    Text {
                        id: detail
                        anchors.right: parent.right
                        anchors.rightMargin: 31 * set.u
                        anchors.verticalCenter: parent.verticalCenter
                        visible: text !== ""
                        textFormat: Text.PlainText
                        text: parent.item.detail || ""
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 28 * set.u
                    }
                }
            }
        }

        // The focused section's settings.
        trailing: Column {
            id: side
            objectName: "setPane"
            width: parent.width
            spacing: (set.info.focus === 0 || set.groups.length > 2 ? 22 : 48) * set.u

            Repeater {
                model: set.groups.length
                delegate: Column {
                    id: group
                    required property int index
                    readonly property var gdata: set.groups[index] || ({})
                    readonly property var rows: gdata.rows || []
                    width: side.width
                    spacing: 16 * set.u

                    // Its label (28 px, a line 1.2 high), and how far a long
                    // list has scrolled.
                    Item {
                        visible: (group.gdata.label || "") !== ""
                        width: parent.width
                        height: 33.6 * set.u
                        Text {
                            objectName: "setLabel"
                            anchors.verticalCenter: parent.verticalCenter
                            textFormat: Text.PlainText
                            text: group.gdata.label || ""
                            color: Theme.text
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 28 * set.u
                        }
                        Text {
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            textFormat: Text.PlainText
                            text: group.gdata.more || ""
                            color: Theme.text
                            font.family: Theme.sans
                            font.weight: Theme.medium
                            font.pixelSize: 28 * set.u
                        }
                    }

                    // The rows on one raised panel, rounded, 2 px of ground
                    // between them.
                    Item {
                        visible: group.rows.length > 0
                        width: parent.width
                        height: list.height
                        Rectangle {
                            anchors.fill: parent
                            radius: 20 * set.u
                            color: Theme.raised
                        }
                        Column {
                            id: list
                            width: parent.width
                            spacing: 2 * set.u
                            Repeater {
                                model: group.rows.length
                                delegate: SettingRow {
                                    required property int index
                                    row: group.rows[index] || ({})
                                    first: index === 0
                                }
                            }
                        }
                    }

                    Text {
                        objectName: "setNote"
                        visible: text !== ""
                        width: parent.width
                        textFormat: Text.PlainText
                        text: group.gdata.note || ""
                        color: set.ink(group.gdata.tone || "")
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 28 * set.u
                        lineHeight: 1.2
                        wrapMode: Text.Wrap
                    }
                }
            }
        }
    }

    // A setting's row: 80 px (64 for a fact, less in a long list of them,
    // 112 for a bar under its
    // words), 32 px in at each side. A choice says what it is (and, muted,
    // what it would be), ticked when chosen; a pad has its icon and, at
    // the right, its battery or state; the volume is a bar. A network
    // has its signal where a pad has its icon, a lock
    // after its name when it's secured, and at the right what it is
    // (Connected, Saved).
    component SettingRow: Ringed {
        id: r
        property var row: ({})
        property bool first
        readonly property string kind: row.kind || ""
        readonly property bool fact: kind === "info"
        // The About list includes this console's sensors, slot and hardware warnings.
        readonly property real factH: Math.min(64 * set.u, (panel.availableContentHeight - group.y
            - list.parent.y - (group.rows.length - 1) * list.spacing) / Math.max(1, group.rows.length))
        readonly property real pad: 32 * set.u
        readonly property bool net: kind === "net"
        readonly property bool iconed: (row.icon || "") !== "" || net
        objectName: "setRow"
        width: side.width
        height: r.fact ? r.factH : (kind === "bar" ? 112 : 80) * set.u
        focused: set.active && !root.modalOpen && row.focused === true
        fill: focused ? Theme.accent : "transparent"

        Rectangle {
            visible: !r.first
            z: -1  // behind the row
            y: -2 * set.u
            width: r.width
            height: 2 * set.u
            color: Theme.ground
        }

        // A network's whole fan, faint, under the bars of its signal.
        Icon {
            visible: r.net && (r.row.icon || "") === ""
            x: icon.x
            y: icon.y
            width: icon.width
            height: icon.height
            opacity: 0.3
            path: visible ? Theme.icons.wifi4 : ""
            color: r.labelColor
            stroke: 1.9
        }
        Icon {
            id: icon
            objectName: "setRowIcon"
            visible: r.iconed
            x: r.pad
            y: (80 * set.u - height) / 2
            width: 44 * set.u
            height: width
            path: (r.row.icon || "") !== "" ? Theme.icons[r.row.icon] || ""
                  : r.net && r.row.signal > 0 ? Theme.icons["wifi" + Math.min(4, r.row.signal)] : ""
            color: r.labelColor
            stroke: r.net && (r.row.icon || "") === "" ? 1.9 : 1.7
        }

        // The words, on a line 80 px high (64 for a fact, 58 past ten, 50
        // past twelve: About's) at the top.
        Item {
            id: line
            x: r.iconed ? icon.x + icon.width + 20 * set.u : r.pad
            width: r.width - x - r.pad
            height: r.fact ? r.factH : 80 * set.u

            Text {
                id: label
                objectName: "setRowLabel"
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, parent.width
                                - (swatch.shown ? swatch.width + 12 * set.u : 0)
                                - (inline.visible ? inline.implicitWidth + 20 * set.u : 0)
                                - (right.visible ? right.implicitWidth + 24 * set.u : 0)
                                - (tick.visible ? tick.width + 20 * set.u : 0)
                                - (chevron.visible ? chevron.width + 20 * set.u : 0) - player.implicitWidth
                                - (lock.visible ? lock.width + 14 * set.u : 0))
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: r.row.label || ""
                color: r.labelColor
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: (r.fact ? 28 : 30) * set.u
            }
            // A pad's player, after its name: the name is what's cut short.
            Text {
                id: player
                visible: text !== ""
                x: label.width
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: r.row.player ? " · " + r.row.player : ""
                color: r.labelColor
                font: label.font
            }
            // A secured network's lock, after its name.
            Icon {
                id: lock
                objectName: "setRowLock"
                visible: r.row.lock === true
                x: label.width + 14 * set.u
                anchors.verticalCenter: parent.verticalCenter
                width: 28 * set.u
                height: width
                path: visible ? Theme.icons.lock : ""
                color: set.panelInk("muted", r.focused)
                stroke: 2
            }
            // Optional color swatch before the inline picker value (e.g. Stick lights).
            Rectangle {
                id: swatch
                objectName: "setRowSwatch"
                readonly property bool shown: r.kind === "picker" && (r.row.swatch || "") !== ""
                visible: shown
                x: label.width + 20 * set.u
                anchors.verticalCenter: parent.verticalCenter
                width: 22 * set.u
                height: width
                radius: width / 2
                color: shown ? r.row.swatch : "transparent"
                border.width: 1.5 * set.u
                border.color: Qt.alpha(r.labelColor, 0.35)
            }
            // The TV mode picker shows the current mode beside its name.
            Text {
                id: inline
                readonly property bool mine: r.kind === "picker"
                visible: mine && text !== ""
                x: label.width + 20 * set.u + (swatch.shown ? swatch.width + 12 * set.u : 0)
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: mine ? r.row.detail || "" : ""
                color: set.panelInk("muted", r.focused)
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * set.u
            }
            // Anything else's, at the right end.
            Text {
                id: right
                objectName: "setRowDetail"
                visible: !inline.mine && text !== ""
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, parent.width * 0.6)
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: !inline.mine ? r.row.detail || "" : ""
                color: set.panelInk(r.row.tone || "muted", r.focused)
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * set.u
            }
            Icon {
                id: tick
                objectName: "setTick"
                visible: r.row.check === true
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: 36 * set.u
                height: width
                path: visible ? Theme.icons.check : ""
                color: r.labelColor
                stroke: 2
            }
            // The TV mode: A opens the list of modes.
            Icon {
                id: chevron
                objectName: "setChevron"
                visible: r.kind === "picker"
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: 32 * set.u
                height: width
                path: visible ? Theme.icons.chevron : ""
                color: set.panelInk("muted", r.focused)
                stroke: 2
            }
            // Volume / brightness bar, between its name and its level.
            Bar {
                visible: r.kind === "volume"
                x: Math.max(180 * set.u, label.implicitWidth + 24 * set.u)
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - x - 140 * set.u
                level: r.row.level
                tone: r.row.tone || ""
            }
        }

        // Storage: how full, under the words.
        Bar {
            visible: r.kind === "bar"
            x: r.pad
            y: 72 * set.u
            width: r.width - 2 * r.pad
            level: r.row.level
            tone: r.row.tone || ""
        }
    }

    // A level from 0 to 1, as a download's bar: the ground, filled in the
    // text's colour (muted while muted, coral when storage is low).
    component Bar: Rectangle {
        id: bar
        property real level: 0
        property string tone
        height: 12 * set.u
        radius: height / 2
        color: Theme.ground
        Rectangle {
            visible: bar.level > 0
            height: parent.height
            width: Math.max(parent.height, parent.width * Math.min(1, bar.level))
            radius: parent.radius
            color: bar.tone === "" ? Theme.text : set.ink(bar.tone)
        }
    }
}
