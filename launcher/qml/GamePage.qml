import QtQuick

Fader {
    id: page

    readonly property real u: root.u
    readonly property var info: backend.page
    readonly property var status: backend.pageStatus
    readonly property var actions: info.actions || []
    readonly property int sel: info.focus || 0
    readonly property real edge: surface.contentInset
    readonly property real side: 200 * u  // the cover
    readonly property real below: Math.max(400 * u, about.y + about.height + 24 * u)  // the buttons and the facts start here
    readonly property real rowGap: 8 * u
    readonly property real rowH: Math.min(84 * u, (floor - below - (actions.length - 1) * rowGap)
                                                  / Math.max(1, actions.length))
    readonly property real step: rowH + rowGap
    readonly property real floor: height - 120 * u - surface.padding

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral
             : t === "accent" ? Theme.accent : t === "dim" ? Theme.muted : Theme.text
    }

    WidePane {
        id: surface
        contentBottom: Math.min(page.floor, Math.max(buttons.y + buttons.height, details.y + details.height))
    }

    Tile {
        objectName: "pageCover"
        x: page.edge
        y: surface.contentTop
        kind: "game"
        target: page.side
        cover: page.info.cover || ({})
    }

    // The name, as the other screens' headings; the state under it.
    Column {
        id: about
        objectName: "about"
        x: page.edge + page.side + 40 * page.u
        y: surface.contentTop - gameName.baselineOffset - nameMetrics.tightBoundingRect.y
        width: page.width - x - page.edge
        spacing: 10 * page.u

        Text {
            id: gameName
            objectName: "pageName"
            width: parent.width
            textFormat: Text.PlainText
            text: page.info.name || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 48 * page.u
            font.letterSpacing: -0.48 * page.u
            elide: Text.ElideRight
            maximumLineCount: 1
            TextMetrics { id: nameMetrics; font: gameName.font; text: gameName.text }
        }

        Text {
            objectName: "pageSubtitle"
            width: parent.width
            visible: text !== ""
            textFormat: Text.PlainText
            text: page.info.subtitle || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 30 * page.u
            elide: Text.ElideRight
            maximumLineCount: 1
        }

        Text {
            objectName: "profileDisclosure"
            width: parent.width
            visible: text !== ""
            textFormat: Text.PlainText
            text: page.info.disclosure || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * page.u
            wrapMode: Text.Wrap
        }

        Item {
            id: stateLine
            readonly property bool marked: (page.status.icon || "") !== ""
            width: parent.width
            height: line.height

            FontMetrics {
                id: lineMetrics
                font: line.font
            }
            Icon {
                visible: stateLine.marked
                // Centred on the first line.
                y: (lineMetrics.height - height) / 2
                width: 30 * page.u
                height: width
                path: stateLine.marked ? Theme.icons[page.status.icon] : ""
                color: page.toneColor(page.status.tone)
                stroke: 2.4
            }
            Text {
                id: line
                objectName: "pageState"
                x: stateLine.marked ? 44 * page.u : 0
                width: parent.width - x
                textFormat: Text.PlainText
                text: page.status.status || ""
                color: page.toneColor(page.status.tone)
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 30 * page.u
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
        }

        Text {
            width: parent.width
            visible: text !== ""
            textFormat: Text.PlainText
            text: page.status.detail || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * page.u
            wrapMode: Text.Wrap
            elide: Text.ElideRight
            maximumLineCount: 2
        }

        Item {
            width: parent.width
            height: 28 * page.u
            visible: page.status.progress !== undefined && page.status.progress > -2
            ProgressBar {
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(parent.width, 640 * page.u)
                height: 12 * page.u
                value: page.status.progress === undefined ? 0 : page.status.progress
                live: page.active && root.live
            }
        }
    }

    Item {
        id: buttons
        objectName: "buttons"
        x: page.edge
        y: page.below
        width: 480 * page.u
        height: page.actions.length ? (page.actions.length - 1) * page.step + page.rowH : 0

        Repeater {
            model: page.actions
            delegate: Ringed {
                focused: index === page.sel && !root.modalOpen
                fill: focused ? Theme.accent : "transparent"
                required property int index
                required property string modelData
                objectName: "pageButton"
                // Let the highlight extend into the gutter. Keep the ink on
                // the cover's left edge through the entire focus pulse.
                focusOriginX: 24 * page.u
                x: -focusOriginX
                y: index * page.step
                width: buttons.width + focusOriginX
                height: page.rowH
                Text {
                    id: actionLabel
                    x: parent.focusOriginX - actionMetrics.tightBoundingRect.x
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width - x - parent.focusOriginX
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: parent.modelData
                    color: parent.labelColor
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: (text.length > 25 ? 24 : 30) * page.u
                    TextMetrics { id: actionMetrics; font: actionLabel.font; text: actionLabel.text }
                }
            }
        }
    }

    // The facts, then the notes, down to the floor and no further: a long
    // address and several notes can't all fit. A
    // line that would cross it isn't drawn, nor anything after it.
    Column {
        id: details
        objectName: "details"
        x: 720 * page.u
        y: page.below + 22 * page.u  // the first line level with the first button's words
        width: page.width - x - page.edge - (repoQr.hasCode ? repoQr.width + 48 * page.u : 0)
        spacing: 14 * page.u
        readonly property real room: page.floor - y

        Text {
            width: parent.width
            visible: text !== ""
            textFormat: Text.PlainText
            text: page.info.description || ""
            color: Theme.text
            font.family: Theme.sans
            font.pixelSize: 28 * page.u
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
        }

        Text {
            objectName: "hardwareNote"
            width: parent.width
            visible: text !== ""
            textFormat: Text.PlainText
            text: page.info.hardwareNote || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * page.u
            wrapMode: Text.Wrap
        }

        Repeater {
            model: page.info.facts || []
            delegate: Item {
                required property var modelData
                width: details.width
                height: Math.max(label.height, value.height)
                opacity: y + height <= details.room ? 1 : 0
                Text {
                    id: label
                    width: 320 * page.u  // "Pre-release available" in full
                    textFormat: Text.PlainText
                    text: parent.modelData.label
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 28 * page.u
                    elide: Text.ElideRight
                }
                Text {
                    id: value
                    x: 340 * page.u
                    width: parent.width - x
                    textFormat: Text.PlainText
                    text: parent.modelData.value
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * page.u
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                }
            }
        }

        Item { width: 1; height: 12 * page.u; visible: (page.info.notes || []).length > 0 }

        Repeater {
            model: page.info.notes || []
            delegate: Text {
                required property string modelData
                width: details.width
                opacity: y + height <= details.room ? 1 : 0
                textFormat: Text.PlainText
                text: modelData
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * page.u
                wrapMode: Text.Wrap
                maximumLineCount: 3
                elide: Text.ElideRight
            }
        }
    }
    Column {
        id: repoQr
        objectName: "repoQr"
        readonly property bool hasCode: (page.info.qr || {}).size > 0
        visible: hasCode && backend.dialog.kind !== "support" && backend.dialog.kind !== "itch"
        width: 256 * page.u
        x: page.width - page.edge - width
        y: page.below + 22 * page.u
        spacing: 14 * page.u
        QrCode { width: parent.width; height: width; qrData: page.info.qr || ({}) }
        Text {
            width: parent.width
            text: "View on GitHub"
            textFormat: Text.PlainText
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * page.u
            horizontalAlignment: Text.AlignHCenter
        }
    }
}
