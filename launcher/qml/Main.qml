// The launcher's window. backend (couchmix_launcher/backend.py) says what
// to show and handles every press; these files only draw it and animate
// between states. look is "content" (the screens: home, with a game
// suspended or not, All games, Game info, ...), "launching" (a game that's
// slow to start), "overlay" (joining or reconnecting over the paused game),
// or "clear" (game in front).
// frozen is true while a game is in front: every animation stops, and
// Behaviors jump straight to their end.
import QtQuick

Item {
    id: root
    width: 1920
    height: 1080

    // Laid out for 1920x1080, and scaled to whatever mode the TV is in; a
    // narrower shape than 16:9 scales by its width.
    readonly property real u: Math.min(height / 1080, width / 1920)
    readonly property real pageMargin: 120 * u
    property real focusPulseAmount: 0.045
    readonly property bool frozen: backend.frozen
    readonly property string look: backend.look
    readonly property string screen: backend.screen
    // The screen is dim or off with nobody using it.
    readonly property bool asleep: backend.sleep !== "awake"
    // Content is on screen and may animate. Not while it sleeps: the
    // window freezes once the veil is down, and a render-thread animator
    // (the pairing screen's spinner) only stops at a sync, which a frozen
    // window never has, so it would go on drawing behind the veil. Stopped
    // as the veil comes down, it's still by the freeze.
    readonly property bool live: look === "content" && !frozen && !asleep && !updating
    readonly property bool inFront: look === "content" || look === "overlay"
    // A console update takes over the page, keeping just its wallpaper.
    readonly property bool updating: inFront && backend.powerScreen.updating === true
    readonly property bool screens: inFront && !updating
    readonly property bool modalOpen: picker.visible || dialog.visible || support.visible || itch.visible
                                      || report.visible || power.visible || parentPanel.visible
    readonly property bool shelfHome: screen === "home" && !profilePage
    readonly property bool browsePage: shelfHome || ["shelves", "search"].includes(root.screen)
    readonly property bool profilePage: screen === "home" && (backend.pmenu.rows || []).length > 0
    readonly property string tabFocus: backend.header.tabFocus || ""
    readonly property bool bottomToast: (toast.visible && toast.atBottom) || (connected.visible && connected.atBottom)

    readonly property int fade: Theme.fade  // Fader.qml's
    readonly property color ground: Theme.ground  // what test_settings_ui reads

    Rectangle {
        objectName: "pageBackground"
        anchors.fill: parent
        visible: root.look === "content" || root.look === "launching" || root.updating
        color: root.ground
        Wallpaper {
            id: pageArt
            pattern: picker.preview ? picker.info.wallpaper : backend.theme.wallpaper
            strength: picker.preview ? picker.info.strength : backend.theme.strength
        }
    }

    Item {
        id: content
        enabled: !root.modalOpen
        anchors.fill: parent
        visible: root.look === "content" && !picker.preview && !root.updating

        TopBar {
            id: bar
            objectName: "topBar"
            heading: root.screen === "search" ? "Search" : root.browsePage ? "Home" : root.profilePage ? "Profile"
                     : root.screen === "settings" ? (backend.header.tab === "controllers" ? "Controllers" : "Settings")
                     : root.screen === "all" ? "Library" : ""
            focused: root.modalOpen ? "" : root.tabFocus
            buttons: root.screen !== "whos" && root.screen !== "session_players" && root.screen !== "hwbench"
            toastVisible: (toast.visible && !toast.atBottom) || (connected.visible && !connected.atBottom)
        }

        AllGames { id: library; anchors.fill: parent; active: root.screen === "all" }
        Settings { anchors.fill: parent; active: root.screen === "settings" }
        ProfileMenu { anchors.fill: parent; active: root.profilePage }
        BrowseShelves { anchors.fill: parent; active: root.browsePage }
        GamePage { anchors.fill: parent; active: root.screen === "game" }
        AudioPairing { anchors.fill: parent; active: root.screen === "audiopair" }
        Order { anchors.fill: parent; active: root.screen === "order" }
        PadTest { anchors.fill: parent; active: root.screen === "padtest" }
        WhosPlaying { anchors.fill: parent; active: root.screen === "whos" }
        ProfileForm { anchors.fill: parent; active: root.screen === "profile" }
        InstallDisk { anchors.fill: parent; active: root.screen === "install" }
        // Wi-Fi, and the first-time setup's own steps.
        WifiPassword { anchors.fill: parent; active: root.screen === "wifipass" }
        WifiJoin { anchors.fill: parent; active: root.screen === "wifijoin" }
        SetupWifi { anchors.fill: parent; active: root.screen === "setupwifi" }
        SetupTv { anchors.fill: parent; active: root.screen === "setuptv" || root.screen === "setup4k" }
        // Developer mode, from Settings > About.
        DevMode { anchors.fill: parent; active: root.screen === "devmode" }
        // Hardware performance check (first-boot, pre-Home re-check, Settings > About).
        HardwareBench { anchors.fill: parent; active: root.screen === "hwbench" }
    }

    // Pairing can be a launcher page or a panel over the game's last frame.
    Pairing {
        anchors.fill: parent
        // Hide the pairing page immediately if an update interrupts its fade.
        visible: root.screens && opacity > 0
        active: root.screens && root.screen === "pairing"
        enabled: !root.modalOpen
    }
    SessionPlayers { anchors.fill: parent }

    Launching {
        anchors.fill: parent
        shown: root.look === "launching"
    }

    // The TV's modes over Settings
    // (under a dialog: the Keep question follows a choice, once the picker
    // has closed).
    Picker {
        id: picker
        anchors.fill: parent
        shown: root.screens
    }

    Dialog {
        id: dialog
        anchors.fill: parent
        shown: root.screens && backend.dialog.kind !== undefined
               && !["support", "itch", "report"].includes(backend.dialog.kind)
    }

    SupportDialog {
        id: support
        anchors.fill: parent
        visible: root.screens && backend.dialog.kind === "support" && !power.visible
    }

    ItchDialog {
        id: itch
        anchors.fill: parent
        visible: root.screens && backend.dialog.kind === "itch" && !power.visible && !root.asleep
    }

    ReportDialog {
        id: report
        anchors.fill: parent
        visible: root.screens && backend.dialog.kind === "report" && !power.visible && !root.asleep
    }

    Rectangle {
        id: connected
        objectName: "itchNotice"
        // Account details must disappear immediately on a profile change.
        // Use the toast slot without retaining text for a fade-out.
        readonly property bool atBottom: !itch.visible && toast.atBottom
        readonly property real leftLimit: itch.visible ? root.pageMargin : toast.leftLimit
        readonly property real rightLimit: itch.visible ? root.width - root.pageMargin : toast.rightLimit
        visible: root.screens && !root.asleep && !power.visible && !picker.visible && !dialog.visible
                 && !support.visible && !report.visible && !parentPanel.visible && connection.text !== ""
        x: Math.max(leftLimit, Math.min((root.width - width) / 2, rightLimit - width))
        y: itch.visible ? Math.max(0, Math.min(24 * root.u, (itch.panelTop - height) / 2))
           : atBottom ? root.height - height - 44 * root.u : 80 * root.u - height / 2
        width: Math.max(64 * root.u, Math.min(rightLimit - leftLimit, connection.implicitWidth + 64 * root.u))
        height: connection.height + (itch.visible ? 16 : 26) * root.u
        radius: Math.min(height / 2, 32 * root.u)
        color: Theme.raised2
        Text {
            id: connection
            objectName: "itchConnected"
            width: parent.width - 64 * root.u
            anchors.centerIn: parent
            text: backend.header.itchNotice || ""
            textFormat: Text.PlainText
            wrapMode: Text.WrapAnywhere
            horizontalAlignment: Text.AlignHCenter
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: (text.length > 60 ? 20 : 28) * root.u
            color: Theme.text
        }
    }

    // The power menu and the screen while the console updates, restarts or shuts down.
    Power {
        id: power
        anchors.fill: parent
        shown: root.inFront
    }

    Toast {
        id: toast
        forceBottom: root.tabFocus !== ""
        leftLimit: atBottom ? root.pageMargin : bar.logoRight + 20 * root.u
        rightLimit: atBottom ? root.width - root.pageMargin : (bar.inSetup || bar.step ? root.width - 320 * root.u : bar.clockLeft - 20 * root.u)
        shown: root.screens && !itch.visible && !report.visible && !connected.visible && root.screen !== "hwbench"
    }

    component SleepFade: NumberAnimation {
        easing.type: Easing.InOutQuad
        function fade(level, current) {
            // A Behavior bound to level can read the old duration on wake.
            stop()
            const shade = level === "dim" ? 0.7 : level === "off" ? 1 : 0
            if (current === shade)
                return
            duration = level === "dim" ? 800 : level === "off" ? 400 : 150
            to = shade
            start()
        }
    }

    // The game covers this entire window. These layers leave input and
    // focus with the game while the launcher itself stays frozen.
    Loader {
        id: gameDim
        readonly property string level: backend.gameDimmed ? "dim" : "awake"
        property real shade: 0
        // A layer whose output goes away never draws again, so its fade
        // stops there. With no output left it also shrinks to nothing, and
        // Qt can crash drawing it just then. Start over with a new one.
        function moved() {
            gameFade.stop()
            shade = 0
            source = ""
            Qt.callLater(show)
        }
        function show() {
            source = "GameDim.qml"
            gameFade.fade(level, shade)
        }
        onLevelChanged: gameFade.fade(level, shade)
        SleepFade {
            id: gameFade
            target: gameDim
            property: "shade"
        }
        // The fade needs the layer first: with only the frozen launcher up,
        // Qt draws nothing and so never advances an animation.
        active: Qt.platform.pluginName === "wayland" && (backend.gameDimmed || shade > 0)
        source: "GameDim.qml"
    }

    Loader {
        active: Qt.platform.pluginName === "wayland" && backend.gameVolume.level !== undefined
        source: "GameVolume.qml"
    }

    ParentPanel {
        id: parentPanel
        anchors.fill: parent
        visible: root.screens && backend.parentPanel.title !== undefined
    }

    // The screen dimming with nobody using it, then going black before
    // couchmix-system turns the output off: a veil over
    // everything, faded in (SLEEP_FADE_MS in backend.py), and quickly out
    // on the press that wakes it. Once it's at its end the window freezes,
    // and nothing more is drawn until then.
    Rectangle {
        id: veil
        objectName: "veil"
        readonly property string level: backend.sleep
        anchors.fill: parent
        color: "black"
        visible: opacity > 0
        opacity: 0
        Component.onCompleted: if (level !== "awake") opacity = level === "dim" ? 0.7 : 1
        onLevelChanged: veilFade.fade(level, opacity)
        SleepFade {
            id: veilFade
            target: veil
            property: "opacity"
            onRunningChanged: backend.anim("sleep", running)
            Component.onDestruction: if (running) backend.anim("sleep", false)
        }
    }
}
