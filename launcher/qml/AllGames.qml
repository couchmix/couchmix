// All games: the whole library as a virtualized grid, recently played first,
// then Add a game. Six tiles per row. Scroll a row at a time, leaving a quarter
// of the next row visible. Hide badges on that row until it scrolls into view.
import QtQuick

Fader {
    id: all

    readonly property real u: root.u
    readonly property int sel: backend.allGames.focus || 0
    readonly property int firstRow: backend.allGames.row || 0
    readonly property var hint: backend.allGames.hint || ({})
    readonly property bool ringOn: active && backend.allGames.ring === true
    readonly property bool animate: active && root.live
    readonly property int cols: 6
    readonly property real tile: 246 * u
    readonly property real grow: 10 * u
    readonly property real gap: 40 * u
    readonly property real pitch: tile + gap
    readonly property real edge: surface.contentInset
    readonly property real rowTop: surface.contentTop
    // The grid's window: from the top of the enlarged tile on the first row
    // to a quarter of the way into the third.
    readonly property real peek: Math.round(tile / u / 4) * u
    readonly property real focusInset: grow + 18 * u
    readonly property real viewTop: rowTop - focusInset
    readonly property int lastVisibleRow: Math.max(0, rowOf(tiles.count - 1) - firstRow)
    readonly property real lastTileBottom: rowTop + lastVisibleRow * pitch + tile
    readonly property real peekBottom: rowTop + 2 * pitch + peek
    readonly property real viewBottom: Math.min(peekBottom, lastTileBottom + focusInset)

    function rowOf(i) { return Math.floor(i / cols) }

    WidePane {
        id: surface
        contentTop: 208 * u
        contentBottom: Math.min(all.peekBottom, all.lastTileBottom)
    }

    Text {
        visible: backend.header.restricted === true && tiles.count === 0
        x: all.edge
        y: all.rowTop
        text: "Ask a parent to add games."
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 30 * all.u
    }

    Item {
        id: view
        objectName: "allView"
        y: all.viewTop
        width: all.width
        height: all.viewBottom - all.viewTop
        clip: true

        GridView {
            id: tiles
            x: all.edge
            y: all.rowTop - all.viewTop
            width: all.cols * all.pitch
            height: Math.max(0, view.height - y)
            clip: false
            interactive: false
            boundsBehavior: Flickable.StopAtBounds
            cellWidth: all.pitch
            cellHeight: all.pitch
            cacheBuffer: Math.ceil(all.pitch)
            model: backend.allTiles

            readonly property real targetY: all.firstRow * all.pitch
            property int lastFirstRow: all.firstRow

            NumberAnimation {
                id: slide
                target: tiles
                property: "contentY"
                duration: Theme.quick
                easing.type: Easing.OutCubic
                onRunningChanged: backend.anim("focus", running)
            }

            function syncScroll(animated) {
                if (animated && all.animate) {
                    slide.to = targetY
                    slide.restart()
                } else {
                    slide.stop()
                    contentY = targetY
                }
            }

            onTargetYChanged: {
                const rowChanged = all.firstRow !== lastFirstRow
                lastFirstRow = all.firstRow
                syncScroll(rowChanged)
            }
            Component.onCompleted: contentY = targetY
            Component.onDestruction: if (slide.running) backend.anim("focus", false)

            Connections {
                target: all
                function onAnimateChanged() {
                    if (!all.animate && slide.running)
                        tiles.syncScroll(false)
                }
            }
            Connections {
                target: backend.allTiles
                function onModelReset() { tiles.syncScroll(false) }
            }

            delegate: Item {
                id: cell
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
                readonly property bool focused: all.active && root.tabFocus === "" && index === all.sel
                readonly property int r: all.rowOf(index)
                readonly property bool peeking: r === all.firstRow + 2

                width: all.pitch
                height: all.pitch

                Tile {
                    id: t
                    objectName: "allTile"
                    readonly property bool focused: cell.focused
                    kind: cell.kind
                    name: cell.name
                    badge: cell.peeking ? "" : cell.badge
                    brief: cell.brief
                    tone: cell.tone
                    icon: cell.icon
                    progress: cell.progress
                    coverUrl: cell.coverUrl
                    coverBg: cell.coverBg
                    coverTitle: cell.coverTitle
                    hasArtwork: cell.hasArtwork
                    target: cell.focused ? all.tile + 2 * all.grow : all.tile
                    side: all.tile + 2 * all.grow
                    x: -(size - all.tile) / 2
                    y: -(size - all.tile) / 2
                    // The two rows in view and the one peeking in; while
                    // the grid slides, the row on its way out too.
                    visible: cell.r >= all.firstRow - (slide.running ? 1 : 0)
                             && cell.r <= all.firstRow + (slide.running ? 3 : 2)
                    ring: cell.focused && all.ringOn && !root.modalOpen

                    Behavior on size {
                        enabled: all.animate
                        NumberAnimation {
                            id: grow
                            duration: t.ring ? 320 : Theme.quick
                            easing.type: t.ring ? Easing.OutBack : Easing.OutCubic
                            easing.overshoot: 1.25
                            onRunningChanged: backend.anim("focus", running)
                        }
                    }
                    Component.onDestruction: if (grow.running) backend.anim("focus", false)
                }
            }
        }
    }

    TileHints {
        objectName: "libraryHints"
        actionObjectName: "libraryAction"
        visible: all.active && root.tabFocus === "" && !root.modalOpen && !root.bottomToast && !!all.hint.label
        x: all.edge
        width: all.width - 2 * x
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 78 * all.u
        hint: all.hint
    }
}
