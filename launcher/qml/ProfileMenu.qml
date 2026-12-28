import QtQuick

Fader {
    id: pm
    readonly property var info: backend.pmenu


    SplitPane {
        id: panel
        contentTop: 208 * u
        objectName: "profileMenu"
        readonly property real portraitSize: 136 * u
        leading: Column {
            width: parent.width
            spacing: 8 * panel.u
            Repeater {
                model: ["Edit profile", "Change profile"]
                delegate: Ringed {
                    required property int index
                    required property string modelData
                    readonly property bool here: index === (pm.info.section || 0)
                    visible: index === 1 || pm.info.guest !== true
                    x: -focusOriginX
                    focusOriginX: 20 * panel.u
                    width: parent.width + focusOriginX
                    height: 84 * panel.u
                    focused: here && !pm.info.inside && root.tabFocus === ""
                    fill: focused ? Theme.accent : here ? Theme.raised : "transparent"
                    Text {
                        textFormat: Text.PlainText
                        x: parent.focusOriginX
                        anchors.verticalCenter: parent.verticalCenter
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * panel.u
                    }
                }
            }
        }
        trailing: Column {
            width: parent.width
            spacing: 20 * panel.u
            Column {
                id: editor
                visible: pm.info.section === 0
                width: parent.width
                spacing: 16 * panel.u
                property string mode: pm.info.editor || ""
                Row {
                    visible: editor.mode === "name"
                    spacing: 18 * panel.u
                    Avatar {
                        width: 60 * panel.u
                        art: pm.info.art || ""
                    }
                    Text {
                        textFormat: Text.PlainText
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Profile name"
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * panel.u
                    }
                }
                Column {
                    width: parent.width
                    spacing: 2 * panel.u
                    visible: editor.mode === ""
                    Repeater {
                        model: pm.info.deletable ? ["Name", "Avatar", "Delete profile"] : ["Name", "Avatar"]
                        delegate: Ringed {
                            id: row
                            required property string modelData
                            required property int index
                            width: editor.width
                            height: 84 * panel.u
                            focused: pm.info.inside === true && pm.info.editRow === index && !root.modalOpen
                            fill: focused ? Theme.accent : Theme.raised
                            Text {
                                textFormat: Text.PlainText
                                x: 26 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                                text: row.modelData
                                color: row.index === 2 ? (row.focused ? Theme.accentInk : Theme.coral) : row.labelColor
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 30 * panel.u
                            }
                            Avatar {
                                objectName: "editRowAvatar"
                                visible: row.index === 1
                                width: 52 * panel.u
                                art: pm.info.art || ""
                                anchors.right: rowValue.left
                                anchors.rightMargin: 14 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                            }
                            Text {
                                textFormat: Text.PlainText
                                id: rowValue
                                anchors.right: parent.right
                                anchors.rightMargin: 26 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                                text: row.index === 0 ? (pm.info.player || "") + "    ›" : row.index === 1 ? (pm.info.art || "") + "    ›" : ""
                                color: row.labelColor
                                font.family: Theme.sans
                                font.pixelSize: 28 * panel.u
                            }
                        }
                    }
                }
                Rectangle {
                    id: nameField
                    visible: editor.mode === "name"
                    width: parent.width
                    height: 74 * panel.u
                    radius: 16 * panel.u
                    color: pm.info.keyRow === -1 ? Theme.accent : Theme.raised
                    transform: FocusLift { item: nameField; selected: pm.info.keyRow === -1 }
                    Text {
                        textFormat: Text.PlainText
                        x: 24 * panel.u
                        anchors.verticalCenter: parent.verticalCenter
                        text: (pm.info.before || "") + "│" + (pm.info.after || "")
                        color: pm.info.keyRow === -1 ? Theme.accentInk : Theme.text
                        font.family: Theme.sans
                        font.pixelSize: 32 * panel.u
                    }
                }
                OnScreenKeyboard {
                    id: keys
                    visible: editor.mode === "name"
                    width: parent.width
                    rows: 5
                    compact: true
                    model: keys.visible ? backend.nameLayout : []
                    focusRow: pm.info.keyRow ?? -1
                    focusCol: pm.info.keyCol ?? 0
                    shiftMode: pm.info.shiftMode || "off"
                    doneLabel: "Save"
                }
                Grid {
                    objectName: "profileAvatarGrid"
                    visible: editor.mode === "avatar"
                    width: parent.width
                    columns: 8
                    spacing: 12 * panel.u
                    Repeater {
                        model: editor.mode === "avatar" ? pm.info.avatars || [] : []
                        delegate: Item {
                            id: choice
                            required property string modelData
                            required property int index
                            readonly property bool current: index === pm.info.cursor
                            width: (editor.width - 7 * 12 * panel.u) / 8
                            height: 92 * panel.u
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: modelData
                            Accessible.focused: current
                            Accessible.checked: pm.info.art === modelData
                            Avatar {
                                id: avatar
                                anchors.centerIn: parent
                                width: 76 * panel.u
                                art: choice.modelData
                                focused: choice.current
                                transform: FocusLift { item: avatar; selected: avatar.focused; gain: 0.18 }
                            }
                        }
                    }
                }
                Text {
                    textFormat: Text.PlainText
                    visible: text.length > 0
                    text: pm.info.note || ""
                    color: Theme.text
                    font.family: Theme.sans
                    font.pixelSize: 24 * panel.u
                }
            }
            Grid {
                id: grid
                objectName: "profileGrid"
                visible: pm.info.section === 1
                width: parent.width
                columns: Math.min(pm.info.columns || 4, (pm.info.rows || []).length || 1)
                columnSpacing: 36 * panel.u
                rowSpacing: 44 * panel.u
                readonly property real cellWidth: (width - (columns - 1) * columnSpacing) / columns

                Repeater {
                    id: players
                    model: pm.info.rows || []
                    delegate: Item {
                        id: tile
                        required property int index
                        required property var modelData
                        readonly property bool adding: modelData.kind === "add"
                        readonly property bool focused: pm.info.inside === true && index === pm.info.focus && !root.modalOpen && root.tabFocus === ""
                        objectName: "profileTile"
                        readonly property int rowStart: index - index % grid.columns
                        readonly property int rowCount: Math.min(grid.columns, players.count - rowStart)
                        transform: Translate {
                            x: (grid.columns - tile.rowCount) * (grid.cellWidth + grid.columnSpacing) / 2
                        }
                        width: grid.cellWidth
                        height: caption.y + caption.height
                        Accessible.role: Accessible.Button
                        Accessible.name: modelData.label

                        Item {
                            id: portrait
                            anchors.horizontalCenter: parent.horizontalCenter
                            width: panel.portraitSize
                            height: width
                            transform: FocusLift {
                                item: portrait
                                selected: tile.focused
                                animate: pm.active && root.live
                                gain: 0.14
                            }

                            Avatar {
                                anchors.fill: parent
                                visible: !tile.adding
                                art: tile.modelData.art || ""
                                guest: tile.modelData.kind === "guest"
                            }
                            Rectangle {
                                anchors.centerIn: parent
                                visible: tile.adding
                                width: 112 * panel.u
                                height: width
                                radius: width / 2
                                color: tile.focused ? Theme.accent : Qt.alpha(Theme.text, 0.16)
                                Icon {
                                    anchors.centerIn: parent
                                    width: 88 * panel.u
                                    height: width
                                    path: Theme.icons.add
                                    color: tile.focused ? Theme.accentInk : Theme.text
                                    stroke: 1.7
                                }
                            }
                        }

                        Rectangle {
                            id: caption
                            objectName: "profileCaption"
                            anchors.horizontalCenter: parent.horizontalCenter
                            y: portrait.y + portrait.height + 22 * panel.u
                            width: Math.min(tile.width, Math.ceil(label.implicitWidth) + 2 + 40 * panel.u + tickSpace)
                            height: 54 * panel.u
                            radius: height / 2
                            readonly property real tickSpace: tile.modelData.check ? 32 * panel.u : 0
                            color: tile.focused ? Theme.accent : "transparent"

                            Icon {
                                visible: tile.modelData.check
                                x: 18 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                                width: 24 * panel.u
                                height: width
                                path: Theme.icons.check
                                color: label.color
                            }
                            Text {
                                textFormat: Text.PlainText
                                id: label
                                objectName: "profileLabel"
                                x: 20 * panel.u + caption.tickSpace
                                width: caption.width - x - 20 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                                text: tile.modelData.label

                                elide: Text.ElideRight
                                color: tile.focused ? Theme.accentInk : Theme.text
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 30 * panel.u
                            }
                        }
                    }
                }
            }
        }
    }
}
