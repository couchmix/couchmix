// The left column selects a section. The right column keeps its title and
// controller legend fixed while the console moves focus through the groups.
import QtQuick

Fader {
    id: settings
    readonly property real u: root.u
    readonly property var info: backend.settings
    readonly property var sections: info.sections || []
    readonly property var groups: info.groups || []
    readonly property bool interactive: active && !root.modalOpen && root.tabFocus === ""
    readonly property real rowInset: 32 * u
    // Use one height for every control in the section, even when a hint is hidden.
    readonly property int controlCount: groups.reduce((count, g) => count + g.rows.filter(row => row.interactive).length, 0)
    readonly property bool hasHints: groups.some(g => g.rows.some(row => row.hint))
    readonly property real controlHeight: (controlCount >= 6 && groups.some(g => g.note) ? 72
                                          : hasHints && controlCount < 7 ? 88 : 80) * u

    SplitPane {
        id: panel
        contentTop: 176 * u
        leading: Column {
            id: sectionsColumn
            objectName: "setSections"
            width: parent.width
            spacing: 8 * panel.u
            Repeater {
                model: settings.sections.length
                delegate: Ringed {
                    required property int index
                    readonly property bool here: index === settings.info.focus
                    objectName: "setSection"
                    focusOriginX: 20 * panel.u
                    x: -focusOriginX
                    width: sectionsColumn.width + focusOriginX
                    height: 66 * panel.u
                    focused: settings.interactive && here && !settings.info.pane
                    fill: focused ? Theme.accent : here ? Theme.raised : "transparent"

                    Text {
                        x: parent.focusOriginX
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - 2 * x
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: (settings.sections[index] || {}).label || ""
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 32 * panel.u
                    }
                }
            }
        }
        trailing: Item {
            id: side
            objectName: "setPane"
            width: parent.width
            height: panel.availableContentHeight

            Text {
                objectName: "setTitle"
                width: parent.width
                height: 66 * panel.u
                verticalAlignment: Text.AlignVCenter
                textFormat: Text.PlainText
                text: settings.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.letterSpacing: -0.48 * panel.u
                font.pixelSize: 44 * panel.u
            }

            // Leave room for the focused row to grow. Extra notices (e.g.
            // rollback and update notes) can make the list taller than the TV.
            Item {
                id: viewport
                // Keep the expanded highlight and its focus pulse inside the clip.
                readonly property real focusMargin: 14 * panel.u
                x: -32 * panel.u
                y: 82 * panel.u - focusMargin
                width: side.width - 2 * x
                height: side.height - y + 24 * panel.u + focusMargin
                readonly property real overflow: Math.max(0, stack.height + 2 * focusMargin - height)
                clip: overflow > 0
                Column {
                    id: stack
                    x: -viewport.x
                    width: side.width
                    spacing: 24 * panel.u
                    y: {
                        const top = viewport.focusMargin
                        if (viewport.overflow > 0 && settings.info.pane) {
                            for (let i = 0; i < groupItems.count; ++i) {
                                const group = groupItems.itemAt(i)
                                if (group && group.rows.some(row => row.focused))
                                    return top - Math.min(viewport.overflow, Math.max(0, group.y + group.height + 2 * top - viewport.height))
                            }
                        }
                        return top
                    }

                    Repeater {
                        id: groupItems
                        model: settings.groups.length
                        delegate: Column {
                            id: group
                            required property int index
                            readonly property var dataRow: settings.groups[index] || ({})
                            readonly property var rows: dataRow.rows || []
                            readonly property bool hasChevron: rows.some(row => row.opens)
                            width: stack.width
                            spacing: (rows[0]?.hint ? 18 : 12) * panel.u

                            Item {
                                visible: !!group.dataRow.label || !!group.dataRow.more
                                width: group.width
                                height: 34 * panel.u
                                Text {
                                    objectName: "setLabel"
                                    anchors.verticalCenter: parent.verticalCenter
                                    textFormat: Text.PlainText
                                    text: group.dataRow.label || ""
                                    color: Theme.muted
                                    font.family: Theme.sans
                                    font.weight: Theme.semibold
                                    font.pixelSize: 28 * panel.u
                                }
                                Text {
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    textFormat: Text.PlainText
                                    text: group.dataRow.more || ""
                                    color: Theme.muted
                                    font.family: Theme.sans
                                    font.weight: Theme.medium
                                    font.pixelSize: 26 * panel.u
                                }
                            }

                            Column {
                                visible: group.rows.length > 0
                                width: group.width
                                Repeater {
                                    model: group.rows.length
                                    delegate: SettingRow {
                                        required property int index
                                        width: group.width
                                        row: group.rows[index] || ({})
                                        pad: settings.rowInset
                                        controlHeight: settings.controlHeight
                                        reserveChevron: group.hasChevron
                                        joinedAbove: !!group.rows[index - 1]?.interactive
                                        joinedBelow: !!group.rows[index + 1]?.interactive
                                        active: settings.interactive
                                    }
                                }
                            }

                            SettingNote {
                                objectName: "setNote"
                                x: group.rows.length ? settings.rowInset : 0
                                width: group.width - x
                                text: group.dataRow.note || ""
                                warning: group.dataRow.tone === "bad"
                            }
                        }
                    }
                }
                Rectangle {
                    visible: viewport.overflow > 0
                    width: 6 * panel.u
                    x: parent.width - width
                    height: parent.height
                    radius: width / 2
                    color: Theme.raised
                    Rectangle {
                        width: parent.width
                        height: parent.height * parent.height / (parent.height + viewport.overflow)
                        radius: width / 2
                        y: (viewport.focusMargin - stack.y) * height / parent.height
                        color: Theme.muted
                    }
                }
            }

            Row {
                objectName: "setHints"
                visible: settings.interactive && !root.bottomToast
                y: side.height + 54 * panel.u
                spacing: 40 * panel.u
                Repeater {
                    model: settings.info.hints || []
                    delegate: Row {
                        id: hint
                        required property var modelData
                        readonly property bool arrows: ["horizontal", "vertical"].includes(modelData.key)
                        spacing: 12 * panel.u
                        Glyph {
                            objectName: "setHintKey"
                            visible: !hint.arrows
                            label: hint.arrows ? "" : hint.modelData.key
                        }
                        Icon {
                            visible: hint.arrows
                            width: 44 * panel.u
                            height: width
                            path: "M2 12h20M7 7l-5 5 5 5M17 7l5 5-5 5"
                            rotation: hint.modelData.key === "vertical" ? 90 : 0
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            textFormat: Text.PlainText
                            text: hint.modelData.label
                            color: Theme.text
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 28 * panel.u
                        }
                    }
                }
            }
        }
    }
}
