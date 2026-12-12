// A list of available choices in Settings, opened with A.
// For example, TV mode lists the display modes. Drawn as the power menu is (Power.qml): the
// screen under the ground's scrim, a raised panel in the middle under its
// title, 84 px rows, the focused one enlarged. Automatic first, saying what
// it would pick; the mode in use ticked. A TV can offer 44, so seven show
// at a time, the list scrolling to the focus, and the title row says
// which ("1–7 of 44"). A chooses (the Keep dialog follows), B goes back.
import QtQuick

Item {
    id: pick
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.picker
    readonly property var rows: info.rows || []
    readonly property bool open: rows.length > 0
    readonly property bool preview: visible && !!info.wallpaper

    visible: shown && open

    // Leave the actual background unobstructed while a pattern is being tried.
    ModalBackdrop { visible: !pick.preview }

    ModalPanel {
        id: panel
        objectName: "picker"
        anchors.centerIn: parent
        width: 760 * pick.u
        height: list.y + list.height + padding + controls.height

        Text {
            objectName: "pickerTitle"
            x: panel.padding + 31 * pick.u
            y: panel.padding + 42 * pick.u - height / 2
            // A network's name can be 32 characters: cut short inside the
            // panel, clear of "1–7 of 44".
            width: Math.min(implicitWidth, parent.width - 2 * x
                            - (pickerMore.text !== "" ? pickerMore.implicitWidth + 24 * pick.u : 0))
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: pick.info.title || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 36 * pick.u
        }
        Text {
            id: pickerMore
            objectName: "pickerMore"
            anchors.right: parent.right
            anchors.rightMargin: panel.padding + 31 * pick.u
            y: panel.padding + 42 * pick.u - height / 2
            textFormat: Text.PlainText
            text: pick.info.more || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * pick.u
        }

        Column {
            id: list
            x: panel.padding
            y: panel.padding + 84 * pick.u
            width: panel.width - 2 * panel.padding
            spacing: 10 * pick.u
            Repeater {
                model: pick.rows
                delegate: Ringed {
                    id: row
                    required property var modelData
                    objectName: "pickerRow"
                    width: list.width
                    height: 84 * pick.u
                    focused: modelData.focused === true
                    fill: focused ? Theme.accent : "transparent"
                    readonly property bool hasSwatch: (modelData.swatch || "") !== ""
                    readonly property real rightEdge: width - 31 * pick.u - (modelData.check === true ? 56 * pick.u : 0) - (hasSwatch ? 44 * pick.u : 0)
                    readonly property real textAvail: Math.max(0, rightEdge - 31 * pick.u)
                    readonly property real detailRoom: Math.max(0, textAvail - 20 * pick.u)

                    Text {
                        id: label
                        x: 31 * pick.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: detail.visible
                            ? Math.min(implicitWidth, Math.max(0, row.detailRoom - Math.min(detail.implicitWidth, row.detailRoom * 0.5)))
                            : Math.min(implicitWidth, row.textAvail)
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: row.modelData.label
                        color: row.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * pick.u
                    }
                    // The display mode Automatic would select.
                    Text {
                        id: detail
                        visible: text !== ""
                        x: label.x + label.width + 20 * pick.u
                        width: Math.min(implicitWidth, Math.max(0, row.rightEdge - x))
                        elide: Text.ElideRight
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: row.modelData.detail || ""
                        // Muted as fitted against the panel and its focused row.
                        color: row.focused ? Theme.accentInk : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 28 * pick.u
                    }
                    Rectangle {
                        objectName: "pickerSwatch"
                        visible: row.hasSwatch
                        anchors.right: parent.right
                        anchors.rightMargin: 31 * pick.u + (row.modelData.check === true ? 56 * pick.u : 0)
                        anchors.verticalCenter: parent.verticalCenter
                        width: 24 * pick.u
                        height: width
                        radius: width / 2
                        color: row.hasSwatch ? row.modelData.swatch : "transparent"
                        border.width: 1.5 * pick.u
                        border.color: Qt.alpha(row.labelColor, 0.35)
                    }
                    Icon {
                        objectName: "pickerTick"
                        visible: row.modelData.check === true
                        anchors.right: parent.right
                        anchors.rightMargin: 31 * pick.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: 36 * pick.u
                        height: width
                        path: Theme.icons.check
                        color: row.labelColor
                        stroke: 2
                    }
                }
            }
        }

        Loader {
            id: controls
            active: pick.preview
            anchors.top: list.bottom
            anchors.left: list.left
            anchors.right: list.right
            height: active ? 172 * pick.u : 0
            sourceComponent: WallpaperControls { info: pick.info }
        }
    }

}
