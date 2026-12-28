// Only interactive rows share the raised surface. Keep values on the right
// and reserve room for their affordances before eliding long device names.
import QtQuick

Ringed {
    id: r
    required property var row
    required property bool active
    required property bool joinedAbove
    required property bool joinedBelow
    required property bool reserveChevron
    required property real pad
    required property real controlHeight

    readonly property string kind: row.kind || ""
    readonly property bool bar: kind === "bar"
    readonly property bool inlineBar: kind === "volume" || (kind === "action" && row.level >= 0)
    readonly property bool toggle: kind === "toggle"
    readonly property bool net: kind === "net"
    readonly property bool fact: kind === "info"
    readonly property bool bad: row.tone === "bad" || row.tone === "coral"
    readonly property color secondary: focused ? Theme.accentInk : bad ? Theme.coral : Theme.muted

    objectName: "setRow"
    focusOriginX: pad
    height: fact ? Math.max(56 * u, right.implicitHeight + 12 * u)
          : bar ? 96 * u : controlHeight
    focused: active && row.focused === true
    fill: focused ? Theme.accent : "transparent"
    // Let the highlight grow around the second line without moving the list.
    fillPaddingY: help.visible ? 10 * u : 0

    // Center a label and hint by their visible letters. The font's line boxes
    // leave more space above the label than below a hint with descenders.
    component Caption: Text {
        id: caption
        property bool tight: false
        TextMetrics { id: metrics; font: caption.font; text: caption.text }
        readonly property rect ink: metrics.tightBoundingRect
        topPadding: tight ? metrics.boundingRect.y - ink.y : 0
        bottomPadding: tight ? ink.height - metrics.height - topPadding : 0
        textFormat: Text.PlainText
        font.family: Theme.sans
    }

    Rectangle {
        z: -1
        anchors.fill: parent
        visible: r.row.interactive === true
        radius: r.radius
        color: Theme.raised
        Rectangle {
            visible: r.joinedAbove
            width: parent.width
            height: r.radius
            color: Theme.raised
        }
        Rectangle {
            visible: r.joinedBelow
            anchors.bottom: parent.bottom
            width: parent.width
            height: r.radius
            color: Theme.raised
        }
        Rectangle {
            visible: r.joinedAbove
            x: r.pad
            width: parent.width - 2 * x
            height: 2 * r.u
            color: Theme.raised2
        }
    }

    Item {
        id: line
        x: r.pad
        width: r.width - 2 * r.pad
        height: r.bar ? 56 * r.u : r.height

        Icon {
            visible: r.net && !r.row.icon
            width: icon.width
            height: width
            anchors.verticalCenter: parent.verticalCenter
            opacity: 0.3
            path: Theme.icons.wifi4
            color: r.labelColor
            stroke: 1.9
        }
        Icon {
            id: icon
            objectName: "setRowIcon"
            visible: !!r.row.icon || r.net
            width: 40 * r.u
            height: width
            anchors.verticalCenter: parent.verticalCenter
            path: r.row.icon ? Theme.icons[r.row.icon] || ""
                  : r.net && r.row.signal > 0 ? Theme.icons["wifi" + Math.min(4, r.row.signal)] : ""
            color: r.labelColor
            stroke: r.net ? 1.9 : 1.7
        }

        Caption {
            id: label
            objectName: "setRowLabel"
            tight: help.visible
            anchors.verticalCenter: parent.verticalCenter
            anchors.verticalCenterOffset: help.visible ? -(help.height + help.anchors.topMargin) / 2 : 0
            x: icon.visible ? icon.width + 20 * r.u : 0
            width: Math.max(0, Math.min(implicitWidth, right.x - x - 24 * r.u
                                    - player.implicitWidth - (lock.visible ? lock.width + 14 * r.u : 0)
                                    - (swatch.visible ? swatch.width + 14 * r.u : 0)))
            elide: Text.ElideRight
            text: r.row.label || ""
            color: r.fact && r.row.detail ? Theme.muted : r.labelColor
            font.weight: r.fact ? Theme.medium : Theme.semibold
            font.pixelSize: (r.fact ? 29 : 31) * r.u
        }
        // Keep the hint inside the highlight so focus never splits a group.
        Caption {
            id: help
            objectName: "setRowHint"
            tight: true
            visible: r.focused && text !== ""
            anchors.top: label.bottom
            anchors.topMargin: 12 * r.u
            x: label.x
            width: Math.min(implicitWidth, line.width - x)
            text: r.row.hint || ""
            fontSizeMode: Text.HorizontalFit
            minimumPixelSize: 20 * r.u
            font.weight: Theme.medium
            font.pixelSize: 24 * r.u
            color: r.labelColor
        }
        Text {
            id: player
            visible: text !== ""
            x: label.x + label.width
            anchors.verticalCenter: parent.verticalCenter
            textFormat: Text.PlainText
            text: r.row.player ? " · " + r.row.player : ""
            color: r.labelColor
            font: label.font
        }
        Icon {
            id: lock
            objectName: "setRowLock"
            visible: r.row.lock === true
            x: label.x + label.width + 14 * r.u
            anchors.verticalCenter: parent.verticalCenter
            width: 28 * r.u
            height: width
            path: Theme.icons.lock
            color: r.secondary
        }
        Rectangle {
            id: swatch
            objectName: "setRowSwatch"
            visible: !!r.row.swatch
            x: right.x - width - 14 * r.u
            anchors.verticalCenter: parent.verticalCenter
            width: 24 * r.u
            height: width
            radius: width / 2
            color: r.row.swatch || "transparent"
            border.width: 1.5 * r.u
            border.color: Qt.alpha(r.labelColor, 0.35)
        }
        Text {
            id: right
            objectName: "setRowDetail"
            visible: text !== ""
            anchors.right: parent.right
            anchors.rightMargin: toggle.visible ? toggle.width + 18 * r.u
                                 : r.reserveChevron && !r.inlineBar && r.row.interactive ? chevron.width + 16 * r.u : 0
            // A long value can share the first line instead of covering the hint.
            anchors.verticalCenter: help.visible && help.x + help.width + 24 * r.u > x
                                    ? label.verticalCenter : parent.verticalCenter
            width: Math.min(implicitWidth, r.fact ? parent.width - Math.min(label.implicitWidth, parent.width * 0.32) - 24 * r.u
                                                 : parent.width * 0.68)
            horizontalAlignment: Text.AlignRight
            wrapMode: r.fact ? Text.Wrap : Text.NoWrap
            maximumLineCount: r.fact ? 2 : 1
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: r.row.detail || ""
            color: (r.fact && r.row.tone !== "muted" && !r.bad) || r.bar ? r.labelColor : r.secondary
            font.family: Theme.sans
            font.weight: r.fact || r.bar ? Theme.semibold : Theme.medium
            font.pixelSize: (r.fact ? 29 : 30) * r.u
        }
        Icon {
            id: chevron
            objectName: "setChevron"
            visible: r.row.opens === true
            anchors.right: parent.right
            anchors.verticalCenter: right.verticalCenter
            width: 32 * r.u
            height: width
            path: Theme.icons.chevron
            color: r.secondary
        }
        Rectangle {
            id: toggle
            objectName: "setToggle"
            visible: r.toggle
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            width: 66 * r.u
            height: 36 * r.u
            radius: height / 2
            color: r.focused ? Theme.accentInk : r.row.check ? Theme.text : Theme.muted
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: 26 * r.u
                height: width
                radius: width / 2
                x: r.row.check ? parent.width - width - 5 * r.u : 5 * r.u
                color: r.focused ? Theme.accent : Theme.ground
            }
        }
        Rectangle {
            id: track
            objectName: "setRowTrack"
            visible: (r.inlineBar || r.bar) && r.row.level >= 0
            x: r.inlineBar ? Math.max(210 * r.u, label.width + 48 * r.u) : 0
            y: r.inlineBar ? (line.height - height) / 2 : 68 * r.u
            width: r.inlineBar ? Math.max(0, line.width - x - 146 * r.u) : line.width
            height: 12 * r.u
            radius: height / 2
            color: Qt.alpha(r.labelColor, 0.22)
            Rectangle {
                id: level
                objectName: "setRowLevel"
                height: parent.height
                width: parent.width * Math.max(0, Math.min(1, r.row.level || 0))
                radius: parent.radius
                color: r.bad ? Theme.coral : r.labelColor
            }
            Rectangle {
                visible: r.kind === "volume" && r.row.interactive === true
                x: level.width - width / 2
                anchors.verticalCenter: parent.verticalCenter
                width: 26 * r.u
                height: width
                radius: width / 2
                color: level.color
            }
        }
    }
}
