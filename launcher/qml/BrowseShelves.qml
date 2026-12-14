// Home and Search share tile delegates with Library. Kept alive via Fader so
// returning to Home does not rebuild shelf tiles or re-upload cover textures.
import QtQuick

Fader {
    id: browse
    readonly property real u: root.u
    readonly property var homeInfo: backend.home.browse || ({})
    readonly property var searchInfo: backend.search || ({})
    property bool showingSearch: root.screen === "search"
    readonly property bool search: showingSearch
    readonly property bool home: !showingSearch
    readonly property var hint: homeInfo.hint || ({})
    readonly property real cardsY: (search ? 400 : 310) * u
    readonly property real cardSide: 246 * u
    readonly property real cardGap: 40 * u
    readonly property bool scrolling: home && (homeInfo.rows || []).length > 2
    readonly property bool optionsOpen: browse.active && home && backend.options.on === "home"

    function syncMode() {
        if (root.screen === "search")
            showingSearch = true
        else if (root.shelfHome || root.screen === "shelves")
            showingSearch = false
    }
    onActiveChanged: if (active) syncMode()
    Connections {
        target: root
        function onScreenChanged() { browse.syncMode() }
    }

    WidePane {
        id: pane
        contentTop: (browse.scrolling ? 164 : browse.home ? 196 : 208) * u
        contentBottom: browse.home ? browse.height - 180 * u : browse.searchInfo.editing && browse.search ? 750 * u : browse.cardsY + 250 * u
    }
    component Label: Text {
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 32 * browse.u
    }
    Ringed {
        id: searchField
        visible: browse.search
        x: pane.contentInset
        y: pane.contentTop
        width: pane.width - 2 * pane.padding
        height: 80 * browse.u
        focused: browse.active && browse.search && browse.searchInfo.field === true && root.tabFocus === "" && (!browse.searchInfo.editing || browse.searchInfo.keyRow === -1)
        fill: focused ? Theme.accent : Theme.raised
        Icon {
            x: 27 * browse.u
            anchors.verticalCenter: parent.verticalCenter
            width: 38 * browse.u
            height: width
            path: Theme.icons.search
            color: parent.labelColor
        }
        Item {
            x: 86 * browse.u
            width: parent.width - x - 27 * browse.u
            height: parent.height
            clip: true
            readonly property real scroll: Math.max(0, before.advanceWidth - width + 6 * browse.u)
            TextMetrics {
                id: before
                font: queryText.font
                text: browse.searchInfo.before || ""
            }
            Label {
                id: queryText
                x: -parent.scroll
                anchors.verticalCenter: parent.verticalCenter
                text: browse.searchInfo.query || browse.searchInfo.placeholder || "Search catalog"
                color: searchField.labelColor
            }
            Rectangle {
                objectName: "searchCaret"
                visible: browse.searchInfo.editing === true
                x: before.advanceWidth - parent.scroll
                width: Math.max(1, 3 * browse.u)
                height: 42 * browse.u
                anchors.verticalCenter: parent.verticalCenter
                color: searchField.labelColor
            }
        }
    }
    Label {
        visible: !browse.home && !(browse.search && browse.searchInfo.editing)
        x: pane.contentInset
        y: (browse.search ? 320 : 208) * browse.u
        width: pane.width - 2 * pane.padding
        elide: Text.ElideRight
        text: browse.searchInfo.title || ""
        font.pixelSize: 44 * browse.u
        font.weight: Theme.bold
    }
    component Cards: Row {
        id: strip
        property var model: null
        property bool current: false
        property int selectedIndex: 0
        property real detailOpacity: 1
        spacing: browse.cardGap
        Repeater {
            model: strip.model
            delegate: Item {
                id: entry
                required property int index
                required property string kind
                required property string name
                required property string badge
                required property string brief
                required property string tone
                required property string icon
                required property real progress
                required property string coverUrl
                required property string coverBg
                required property string coverTitle
                required property bool hasArtwork
                readonly property bool selected: strip.current && index === strip.selectedIndex && root.tabFocus === "" && !(browse.search && browse.searchInfo.field)
                readonly property bool jacket: kind === "game"
                readonly property bool intro: ["search", "repo", "devmode"].includes(kind)
                width: intro ? 2 * browse.cardSide + browse.cardGap : browse.cardSide
                height: browse.cardSide
                Tile {
                    objectName: "shelfTile"
                    parent: browse.optionsOpen && entry.selected ? menuTileSlot : entry
                    visible: !entry.intro
                    anchors.centerIn: parent
                    target: entry.selected ? 258 * browse.u : browse.cardSide
                    side: 258 * browse.u
                    kind: entry.kind
                    ring: entry.selected && !browse.optionsOpen && !root.modalOpen
                    detailOpacity: strip.detailOpacity
                    badge: entry.badge
                    brief: entry.brief
                    tone: entry.tone
                    icon: entry.icon
                    progress: entry.progress
                    name: entry.name
                    coverUrl: entry.coverUrl
                    coverBg: entry.coverBg
                    coverTitle: entry.coverTitle
                    hasArtwork: entry.hasArtwork
                }
                Loader {
                    anchors.fill: parent
                    active: entry.intro
                    sourceComponent: StartCard {
                        kind: entry.kind
                        title: entry.name
                        selected: entry.selected && !root.modalOpen
                    }
                }
            }
        }
    }
    Cards {
        visible: !browse.home && !(browse.search && browse.searchInfo.editing)
        x: pane.contentInset
        y: browse.cardsY
        model: backend.searchTiles
        current: browse.active && browse.search
        selectedIndex: browse.searchInfo.index ?? 0
    }
    Label {
        visible: browse.search && !browse.searchInfo.editing && browse.searchInfo.count === 0
        x: pane.contentInset
        y: browse.cardsY + 28 * browse.u
        width: pane.width - 2 * pane.padding
        wrapMode: Text.Wrap
        text: browse.searchInfo.status || ""
        color: Theme.muted
    }
    Item {
        id: viewport
        visible: browse.home
        x: pane.contentInset - 30 * browse.u
        y: pane.contentTop - 44 * browse.u
        width: browse.width - 2 * x
        height: pane.contentBottom + 28 * browse.u - y
        clip: true
        readonly property real edgeFadeHeight: 52 * browse.u
        // Cover the outermost raster sample even at fractional viewport coordinates.
        readonly property int edgeBleed: 2
        readonly property real pitch: (browse.scrolling ? 352 : 368) * browse.u
        readonly property real cardTop: (browse.scrolling ? 76 : 82) * browse.u
        Item {
            id: feed
            objectName: "homeShelfFeed"
            width: parent.width
            height: shelves.count > 0 ? (shelves.count - 1) * viewport.pitch + viewport.cardTop + browse.cardSide : 0
            readonly property int firstShelf: browse.homeInfo.first || 0
            y: {
                const atTop = pane.contentTop - viewport.y
                const atBottom = pane.contentBottom - viewport.y - height
                const rowOffset = viewport.edgeFadeHeight - firstShelf * viewport.pitch
                return Math.min(atTop, Math.max(atBottom, rowOffset))
            }
            Behavior on y {
                enabled: browse.active && browse.home && root.live
                NumberAnimation { duration: 260; easing.type: Easing.InOutSine }
            }
            Repeater {
                id: shelves
                model: (browse.homeInfo.rows || []).length
                delegate: Item {
                    id: shelfRow
                    required property int index
                    readonly property var row: (browse.homeInfo.rows || [])[index] || ({})
                    x: 30 * browse.u
                    y: index * viewport.pitch
                    width: parent.width - 2 * x
                    height: viewport.pitch
                    visible: y + feed.y + height > 0 && y + feed.y < viewport.height
                    Label {
                        y: 2 * browse.u
                        width: parent.width
                        elide: Text.ElideRight
                        text: (shelfRow.row.title || "") + (shelfRow.row.listing ? "   ·   " + shelfRow.row.listing : "")
                        font.pixelSize: 44 * browse.u
                        font.letterSpacing: -1.5 * browse.u
                        font.weight: Theme.bold
                    }
                    Cards {
                        objectName: shelfRow.index === 0 ? "continuePlaying" : ""
                        y: viewport.cardTop
                        // Leave only artwork in the upper peek. Restore titles as
                        // the row moves back into view, including mid-scroll reversals.
                        readonly property real bottomInView: feed.y + shelfRow.y + y + browse.cardSide
                        detailOpacity: Math.max(0, Math.min(1, (bottomInView - 90 * browse.u) / (90 * browse.u)))
                        current: browse.active && browse.home && shelfRow.index === browse.homeInfo.current
                        selectedIndex: shelfRow.row.index ?? 0
                        model: backend.shelfModel(shelfRow.index)
                    }
                    Label {
                        visible: (shelfRow.row.count || 0) === 0
                        y: 100 * browse.u
                        width: parent.width
                        wrapMode: Text.Wrap
                        text: shelfRow.row.status || "No games yet"
                        color: Theme.muted
                    }
                }
            }
        }
        component ShelfFade: Canvas {
            id: fade
            property bool fadeBottom: false
            width: viewport.width
            height: viewport.edgeFadeHeight + viewport.edgeBleed
            visible: opacity > 0
            // Fade into the matching strip of the page. The strip stays put
            // while the shelves move, so scrolling only changes its opacity.
            readonly property color base: Theme.ground
            readonly property var art: pageArt.item
            readonly property real strength: pageArt.opacity
            onBaseChanged: requestPaint()
            onStrengthChanged: requestPaint()
            onArtChanged: requestPaint()
            onWidthChanged: requestPaint()
            onHeightChanged: requestPaint()
            Connections {
                target: fade.art
                function onPainted() { fade.requestPaint() }
            }
            onPaint: {
                const ctx = getContext("2d")
                ctx.reset()
                ctx.fillStyle = base
                ctx.fillRect(0, 0, width, height)
                if (art && art.available) {
                    const r = mapToItem(art, 0, 0, width, height)
                    ctx.globalAlpha = strength
                    ctx.drawImage(art, r.x, r.y, r.width, r.height, 0, 0, width, height)
                    ctx.globalAlpha = 1
                }
                const edge = ctx.createLinearGradient(0, fadeBottom ? height : 0, 0, fadeBottom ? 0 : height)
                edge.addColorStop(.12, "black")
                edge.addColorStop(1, "transparent")
                ctx.globalCompositeOperation = "destination-in"
                ctx.fillStyle = edge
                ctx.fillRect(0, 0, width, height)
            }
        }
        ShelfFade {
            objectName: "homeTopFade"
            anchors.top: parent.top
            anchors.topMargin: -viewport.edgeBleed
            opacity: Math.max(0, Math.min(1, -feed.y / viewport.edgeFadeHeight))
        }
        ShelfFade {
            objectName: "homeBottomFade"
            anchors.bottom: parent.bottom
            anchors.bottomMargin: -viewport.edgeBleed
            fadeBottom: true
            opacity: Math.max(0, Math.min(1, (feed.y + feed.height - viewport.height) / viewport.edgeFadeHeight))
        }
    }

    Item {
        objectName: "homeHints"
        visible: browse.active && browse.home && root.tabFocus === "" && !root.modalOpen && !browse.optionsOpen && !!browse.hint.label
        x: pane.contentInset
        width: browse.width - 2 * x
        height: 44 * browse.u
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 78 * browse.u
        Glyph { id: confirm; label: browse.hint.button || "" }
        Label {
            objectName: "homeAction"
            anchors.left: confirm.right
            anchors.leftMargin: 14 * browse.u
            anchors.right: options.left
            anchors.rightMargin: 36 * browse.u
            anchors.verticalCenter: parent.verticalCenter
            text: browse.hint.label || ""
            elide: Text.ElideRight
        }
        Row {
            id: options
            anchors.right: parent.right
            visible: !!browse.hint.options
            spacing: 14 * browse.u
            Glyph { label: browse.hint.options || "" }
            Label { text: "Options"; anchors.verticalCenter: parent.verticalCenter }
        }
    }
    ModalBackdrop { visible: browse.optionsOpen }
    // Lift the actual game tile above the veil while its shelf slot stays in place.
    Item {
        id: menuTileSlot
        visible: browse.optionsOpen
        readonly property int col: (backend.options.index || 0) % 6
        x: pane.contentInset + col * (browse.cardSide + browse.cardGap)
        y: viewport.y + feed.y + viewport.cardTop
        width: browse.cardSide
        height: width
    }
    OptionsMenu {
        visible: browse.optionsOpen
        x: menuTileSlot.col < 4 ? menuTileSlot.x + 280 * browse.u : menuTileSlot.x - width - 36 * browse.u
        y: Math.min(menuTileSlot.y, browse.height - height - 120 * browse.u)
        items: backend.options.items || []
        current: backend.options.focus || 0
    }
    Item {
        id: keyboard
        objectName: "searchKeyboard"
        readonly property real keyGap: 10 * browse.u
        readonly property real columnPitch: (width + keyGap) / 12
        readonly property real rowPitch: 80 * browse.u
        visible: browse.search && browse.searchInfo.editing === true
        anchors.left: searchField.left
        anchors.right: searchField.right
        y: 329 * browse.u
        Repeater {
            model: parent.visible ? backend.kbLayout : []
            delegate: Ringed {
                required property var modelData
                objectName: "searchKey"
                x: modelData.col * keyboard.columnPitch
                y: modelData.row * keyboard.rowPitch
                width: modelData.span * keyboard.columnPitch - keyboard.keyGap
                height: modelData.rowspan * keyboard.rowPitch - keyboard.keyGap
                focused: browse.active && browse.searchInfo.keyRow === modelData.row && browse.searchInfo.keyCol === modelData.col
                fill: focused ? Theme.accent : Theme.raised
                Label {
                    anchors.centerIn: parent
                    text: parent.modelData.action === "done" ? "Search" : browse.searchInfo.shift ? parent.modelData.upper : parent.modelData.label
                    color: parent.labelColor
                }
            }
        }
    }
}
