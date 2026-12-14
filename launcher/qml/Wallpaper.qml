import QtQuick

// One background for the whole window, including the full-size Settings preview.
// Only Cover light needs to know which game has focus.
Loader {
    id: wallpaper
    objectName: "wallpaper"
    required property string pattern
    required property int strength
    active: pattern !== "flat"
    opacity: strength / 100

    // Use a single cached raster independent of TV resolution.
    transform: Scale {
        xScale: wallpaper.width ? wallpaper.parent.width / wallpaper.width : 1
        yScale: wallpaper.height ? wallpaper.parent.height / wallpaper.height : 1
    }

    sourceComponent: WallpaperArt {
        pattern: wallpaper.pattern
        cover: {
            if (pattern !== "cover") return null
            if (root.look === "launching") return backend.launch.cover
            if (root.screen === "game") return backend.page.cover
            if (root.screen === "all") return backend.allGames.cover || null
            if (root.screen === "search") return backend.search.cover || null
            return backend.home.browse?.cover || null
        }
    }
}
