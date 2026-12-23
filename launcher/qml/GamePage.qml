import QtQuick

Fader {
    id: page

    readonly property real u: root.u
    readonly property var info: backend.page
    readonly property var status: backend.pageStatus
    readonly property bool managing: info.details === true
    readonly property var facts: info.facts || []
    readonly property var highlights: facts.filter(f => f.icon && (managing || f.icon !== "storage"))
    readonly property real contentX: jacket.x + jacket.width + (managing ? 96 : 88) * u
    readonly property real endX: width - surface.contentInset
    readonly property real below: about.y + about.height + (managing ? 78 : 54) * u
    readonly property real room: surface.contentBottom - surface.contentTop

    function currentPage(count) {
        return (((info.detailPage || 0) % count) + count) % count
    }

    WidePane {
        id: surface
        contentTop: 172 * u
        contentBottom: page.height - 84 * u
    }

    component Label: Text {
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * page.u
        elide: Text.ElideRight
    }

    component Pager: Row {
        required property int current
        required property int pages
        spacing: 20 * page.u
        Glyph { label: page.info.previous || "" }
        Label {
            anchors.verticalCenter: parent.verticalCenter
            text: (parent.current + 1) + " / " + parent.pages
        }
        Glyph { label: page.info.next || "" }
    }

    GameJacket {
        id: jacket
        x: surface.contentInset
        y: surface.contentTop + (page.managing ? 0 : (page.room - height) / 2)
        width: (page.managing ? 600 : 800) * page.u
        info: page.info
    }

    Column {
        id: about
        objectName: "about"
        x: page.contentX
        y: surface.contentTop + (page.managing ? 0 : (page.room - height - 54 * page.u - buttons.height) / 2)
        width: page.endX - x
        spacing: 12 * page.u

        Label {
            width: parent.width
            visible: page.managing
            height: 44 * page.u
            verticalAlignment: Text.AlignVCenter
            text: "Details"
            font.weight: Theme.bold
            color: Theme.accent
        }

        Label {
            objectName: "pageName"
            width: parent.width
            text: page.info.name || ""
            font.weight: Theme.bold
            font.pixelSize: (page.managing ? 76 : 104) * page.u
            font.letterSpacing: -2.2 * page.u
            height: (page.managing ? 96 : 132) * page.u
            verticalAlignment: Text.AlignVCenter
            wrapMode: Text.Wrap
            fontSizeMode: Text.Fit
            minimumPixelSize: 34 * page.u
            maximumLineCount: page.managing ? 2 : 3
        }

        Row {
            objectName: "gameHighlights"
            visible: page.highlights.length > 0
            transformOrigin: Item.Left
            scale: Math.min(1, about.width / Math.max(1, implicitWidth))
            topPadding: page.managing ? 14 * page.u : 0
            bottomPadding: page.managing ? 0 : 10 * page.u
            spacing: 36 * page.u
            Repeater {
                model: page.highlights
                delegate: Row {
                    required property var modelData
                    required property int index
                    spacing: 14 * page.u
                    Rectangle {
                        visible: parent.index > 0
                        width: 2 * page.u
                        height: 36 * page.u
                        color: Theme.raised2
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    Item { visible: parent.index > 0; width: 8 * page.u; height: 1 }
                    Icon {
                        width: (page.managing ? 36 : 44) * page.u
                        height: width
                        anchors.verticalCenter: parent.verticalCenter
                        path: Theme.icons[parent.modelData.icon]
                        color: !page.managing && parent.modelData.icon === "pad" ? Theme.accent : Theme.muted
                    }
                    Label {
                        anchors.verticalCenter: parent.verticalCenter
                        width: Math.min(implicitWidth, 400 * page.u)
                        text: parent.modelData.value + (parent.modelData.icon === "clock" ? " played" : "")
                        font.weight: Theme.semibold
                        font.pixelSize: (page.managing ? 30 : 34) * page.u
                    }
                }
            }
        }

        component Message: Label {
            visible: text !== ""
            width: about.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
        }
        Message {
            text: page.managing ? "" : page.info.listing || ""
            color: Theme.muted
        }
        Row {
            id: state
            visible: !!page.status.status
            readonly property string tone: page.status.tone || ""
            readonly property color ink: tone === "busy" ? Theme.sky : tone === "bad" ? Theme.coral
                : tone === "accent" ? Theme.accent : Theme.muted
            spacing: 12 * page.u

            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: 30 * page.u
                height: width
                radius: width / 2
                visible: state.tone === "ok"
                color: Theme.light ? "#13855C" : "#52DFAC"
                Icon {
                    anchors.centerIn: parent
                    width: 24 * page.u
                    height: width
                    path: Theme.icons.check
                    color: Theme.ground
                    stroke: 3
                }
            }
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                visible: !!page.status.icon
                width: 32 * page.u
                height: width
                path: Theme.icons[page.status.icon] || ""
                color: state.ink
                stroke: 2.4
            }
            Label {
                objectName: "pageState"
                width: about.width - 46 * page.u
                text: page.status.status || ""
                color: state.ink
                font.pixelSize: 30 * page.u
                font.weight: Theme.semibold
                wrapMode: Text.Wrap
                maximumLineCount: 2
            }
        }

        ProgressBar {
            visible: (page.status.progress ?? -2) > -2
            width: parent.width
            height: 14 * page.u
            value: page.status.progress ?? 0
            live: page.active && root.live
        }

        Message { text: page.status.detail || ""; color: Theme.muted }
        Message {
            objectName: "hardwareNote"
            text: page.info.hardwareNote || ""
            color: page.info.hardwareTone === "bad" ? Theme.coral : Theme.muted
        }
        Message { objectName: "profileDisclosure"; text: page.info.disclosure || "" }

        // Keep all of the catalog description readable. Leave space for
        // warnings and buttons first, then turn whole lines with LB and RB.
        Item {
            id: story
            visible: !page.managing && !!description.text
            width: parent.width
            readonly property real line: Math.round(46 * page.u)
            readonly property real room: page.room - y - buttons.height - 66 * page.u
            readonly property bool paged: description.lineCount * line > room
            readonly property int rows: Math.max(1, Math.floor((room - (paged ? 58 * page.u : 0)) / line))
            readonly property int pages: Math.max(1, Math.ceil(description.lineCount / rows))
            readonly property int current: page.currentPage(pages)
            height: 12 * page.u + excerpt.height + (paged ? 58 * page.u : 0)
            Item {
                id: excerpt
                y: 12 * page.u
                width: parent.width
                height: Math.min(story.rows, description.lineCount) * story.line
                clip: story.paged
                Label {
                    id: description
                    objectName: "gameDescription"
                    width: parent.width
                    y: -story.current * story.rows * story.line
                    text: page.info.description || ""
                    wrapMode: Text.Wrap
                    elide: Text.ElideNone
                    font.pixelSize: 36 * page.u
                    color: Qt.alpha(Theme.text, .86)
                    lineHeightMode: Text.FixedHeight
                    lineHeight: story.line
                }
            }
            Pager {
                objectName: "descriptionPager"
                visible: story.paged
                current: story.current
                pages: story.pages
                anchors.bottom: parent.bottom
            }
        }
    }

    Rectangle {
        visible: page.managing
        x: page.contentX
        width: page.endX - x
        y: page.below - 40 * page.u
        height: Math.max(1, 2 * page.u)
        color: Theme.raised2
    }

    GameActions {
        id: buttons
        objectName: "buttons"
        x: page.contentX
        y: page.below
        width: page.managing ? 476 * page.u : about.width
        height: page.managing ? details.height : implicitHeight
        info: page.info
    }

    // Notes and facts can outgrow the column independently of the actions.
    // Turn whole pages so a label stays with its value at every TV size.
    Item {
        id: details
        objectName: "details"
        visible: page.managing
        x: buttons.actions.length ? buttons.x + buttons.width + 80 * page.u : page.contentX
        y: page.below
        width: page.endX - x
        height: Math.max(0, (actionNote.visible ? actionNote.y - 16 * page.u : footer.y - 28 * page.u) - y)

        readonly property var rows: visible ? page.facts.filter(f => !f.icon).concat(page.info.notes || []) : []
        readonly property int capacity: Math.max(1, Math.floor(height / (80 * page.u)))
        readonly property int pages: Math.max(1, Math.ceil(rows.length / capacity))
        readonly property int current: page.currentPage(pages)
        readonly property real pitch: Math.min(98 * page.u, height / Math.max(1, Math.min(capacity, rows.length)))

        Repeater {
            model: details.rows.slice(details.current * details.capacity, (details.current + 1) * details.capacity)
            delegate: Column {
                required property var modelData
                required property int index
                readonly property bool note: typeof modelData === "string"
                width: details.width
                y: index * details.pitch
                spacing: 3 * page.u
                Label {
                    width: parent.width
                    visible: !parent.note
                    text: parent.modelData.label || ""
                    font.pixelSize: 25 * page.u
                    color: Theme.muted
                }
                Label {
                    width: parent.width
                    text: parent.note ? parent.modelData : parent.modelData.value
                    font.pixelSize: (parent.note ? 26 : 30) * page.u
                    font.weight: parent.note ? Theme.medium : Theme.semibold
                    wrapMode: parent.note ? Text.Wrap : Text.NoWrap
                    maximumLineCount: parent.note ? 2 : 1
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 24 * page.u
                }
            }
        }
    }

    Label {
        id: actionNote
        objectName: "pageActionNote"
        visible: page.managing && !!page.info.actionNote
        x: details.x
        y: footer.y - height - 20 * page.u
        width: details.width
        wrapMode: Text.Wrap
        elide: Text.ElideNone
        text: page.info.actionNote || ""
        font.pixelSize: 25 * page.u
        color: Theme.muted
    }

    Item {
        id: footer
        visible: page.managing && !root.bottomToast
        x: page.contentX
        y: surface.contentBottom - height
        width: page.endX - x
        height: backHint.height

        Pager {
            objectName: "detailPager"
            visible: details.pages > 1
            current: details.current
            pages: details.pages
            anchors.verticalCenter: parent.verticalCenter
        }
        Row {
            id: backHint
            objectName: "backToGame"
            anchors.right: parent.right
            spacing: 14 * page.u
            Glyph { label: page.info.back || "" }
            Label {
                anchors.verticalCenter: parent.verticalCenter
                text: "Back to game"
            }
        }
    }
}
