// Shared colors and typography for Soft white and Midnight.
pragma Singleton
import QtQuick

QtObject {
    readonly property var v: backend.theme
    readonly property bool light: v.light === true
    readonly property color ground: v.ground  // the background
    readonly property color raised: v.raised  // panels, a step from the ground
    readonly property color raised2: v.raised2  // a panel's focused row, the avatar
    readonly property color keyChar: light ? ground : raised2  // character keycaps
    readonly property color keyAction: light ? raised2 : raised  // modifier/action keycaps
    readonly property color keyBorder: Qt.alpha(text, light ? 0.10 : 0.08)
    readonly property color text: v.text
    readonly property color muted: v.muted
    readonly property color accent: v.accent
    readonly property color accentInk: v.accentInk
    readonly property color sky: v.sky  // downloading
    readonly property color coral: v.coral  // can't be played, failed
    readonly property color scrim: v.scrim  // behind a menu: translucent charcoal
    readonly property string sans: "Figtree"  // launcher/fonts, loaded by app.py
    // The three weights are Figtree 600, 700 and 800 (launcher/fonts).
    readonly property int medium: Font.DemiBold
    readonly property int semibold: Font.Bold
    readonly property int bold: Font.ExtraBold
    readonly property real gutter: 48  // layout and modal insets in 1080p pixels
    readonly property int quick: 150  // focus moves
    readonly property int fade: 180  // screens

    // The stroke icons, 24 by 24 SVG paths (Icon.qml draws them).
    readonly property var icons: ({
        search: "M20.5 20.5l-6-6M16 10a6 6 0 1 1-12 0a6 6 0 1 1 12 0",
        gear: "M19.11 9.94L21.48 10.5L21.48 13.5L19.11 14.06L18.48 15.56L19.77 17.64L17.64 19.77L15.56 18.48L14.06 19.11L13.5 21.48L10.5 21.48L9.94 19.11L8.44 18.48L6.36 19.77L4.23 17.64L5.52 15.56L4.89 14.06L2.52 13.5L2.52 10.5L4.89 9.94L5.52 8.44L4.23 6.36L6.36 4.23L8.44 5.52L9.94 4.89L10.5 2.52L13.5 2.52L14.06 4.89L15.56 5.52L17.64 4.23L19.77 6.36L18.48 8.44ZM15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0z",
        pad: "M7.5 7h9A4.5 4.5 0 0 1 21 11.5v1.8a3.7 3.7 0 0 1-6.7 2.2L13.3 14h-2.6l-1 1.5A3.7 3.7 0 0 1 3 13.3v-1.8A4.5 4.5 0 0 1 7.5 7zM8 9.8v3.4M6.3 11.5h3.4M15.5 10.5h.01M17.5 12.5h.01",
        person: "M16 8a4 4 0 1 1-8 0a4 4 0 1 1 8 0M4.5 20a7.5 6.5 0 0 1 15 0",
        clock: "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18zM12 7v5l3.5 2",
        storage: "M3 13l2.5-8h13l2.5 8M5 13h14a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-2a2 2 0 0 1 2-2zM6.5 16h.1M10 16h.1",
        headphones: "M3 15v-3a9 9 0 0 1 18 0v3M3 15a3 3 0 0 1 3-3h2v9H6a3 3 0 0 1-3-3zM21 15a3 3 0 0 0-3-3h-2v9h2a3 3 0 0 0 3-3z",
        check: "M5 12.5l4.5 4.5L19 7.5",
        all: "M4.5 4.5h6v6h-6zM13.5 4.5h6v6h-6zM4.5 13.5h6v6h-6zM13.5 13.5h6v6h-6z",
        add: "M12 5v14M5 12h14",
        // Developer mode: code's angle brackets.
        code: "M8.5 7L3.5 12l5 5M15.5 7l5 5-5 5",
        busy: "M12 4v11M7.5 10.5 12 15l4.5-4.5M5 20h14",
        pause: "M9 6v12M15 6v12",
        bad: "M12 7v6M12 17h.01M12 3a9 9 0 1 1 0 18a9 9 0 1 1 0-18z",
        // Change player order: a list, and an arrow down its side.
        order: "M4 7h10M4 12h10M4 17h10M19 5v13M16 15l3 3 3-3",
        // A row that opens a list to choose from (the TV mode).
        chevron: "M9 5.5l6.5 6.5-6.5 6.5",
        // The buttons that aren't letters: the Home button and the
        // Menu/Options button's lines (the controller diagram), and a
        // PlayStation pad's ○ (the hold prompt).
        home: "M3 10.5L12 3l9 7.5M5.5 9v11h5v-6h3v6h5V9",
        menu: "M5 7h14M5 12h14M5 17h14",
        circle: "M12 5a7 7 0 1 1 0 14a7 7 0 1 1 0-14z",
        // A network's signal: a dot and up to three arcs,
        // one more for each bar; wifi4 is the whole fan, drawn faintly
        // under the bars a network has.
        wifi1: "M12 19.5h.01",
        wifi2: "M12 19.5h.01M9.17 16.17a4 4 0 0 1 5.66 0",
        wifi3: "M12 19.5h.01M9.17 16.17a4 4 0 0 1 5.66 0M6.34 13.34a8 8 0 0 1 11.32 0",
        wifi4: "M12 19.5h.01M9.17 16.17a4 4 0 0 1 5.66 0M6.34 13.34a8 8 0 0 1 11.32 0M3.51 10.51a12 12 0 0 1 16.98 0",
        // A secured network.
        lock: "M8 11V8.5a4 4 0 0 1 8 0V11M6 11h12v9H6z",
        // A network cable's socket.
        ethernet: "M4 6h16v12H4zM8.5 18v-3h7v3M8 9v2M11 9v2M13 9v2M16 9v2",
        // On-screen keyboard keys and password visibility toggle.
        shift: "M12 4.5L19.5 12H15v7.5H9V12H4.5z",
        backspace: "M21 6H9.5L4 12l5.5 6H21zM12.5 9.5l5 5M17.5 9.5l-5 5",
        eye: "M2.5 12C4.7 8 8 6 12 6s7.3 2 9.5 6c-2.2 4-5.5 6-9.5 6s-7.3-2-9.5-6zM12 9a3 3 0 1 0 0 6a3 3 0 1 0 0-6z",
        eyeOff: "M3 3l18 18M10.2 10.2a2.6 2.6 0 0 0 3.6 3.6M6.2 7.2C4.5 8.5 3.2 10.2 2.5 12c2.2 4 5.5 6 9.5 6c1.6 0 3.1-.3 4.4-.9M19.8 15.2c.7-.9 1.3-2 1.7-3.2c-2.2-4-5.5-6-9.5-6c-.9 0-1.8.1-2.6.3",
        caretLeft: "M15 6l-6 6 6 6",
        caretRight: "M9 6l6 6-6 6",
        // Hardware performance check: speedometer gauge, GPU layers, CPU die, RAM stick, clock.
        gauge: "M4.64 17.75A8.5 8.5 0 1 1 19.36 17.75M12 14.7L16.3 9.8M12 13.5a1.2 1.2 0 1 1 0 2.4a1.2 1.2 0 1 1 0-2.4z",
        gpu: "M12 3.5L3.5 8L12 12.5L20.5 8ZM3.5 12.5L12 17L20.5 12.5M3.5 17L12 21.5L20.5 17",
        cpu: "M7.5 7.5h9v9h-9zM10 10h4v4h-4zM9.5 4v3.5M14.5 4v3.5M9.5 16.5v3.5M14.5 16.5v3.5M4 9.5h3.5M4 14.5h3.5M16.5 9.5h3.5M16.5 14.5h3.5",
        memory: "M3.5 6.5h17v8.5h-17zM7.5 9.5v2.5M12 9.5v2.5M16.5 9.5v2.5M6.5 15v3M10.2 15v3M13.8 15v3M17.5 15v3",
        clock: "M12 3.5a8.5 8.5 0 1 1 0 17a8.5 8.5 0 1 1 0-17zM12 7.5v4.5l3 2"
    })

    // How wide to make a wrapping text so it takes no more lines than it
    // must at most px wide, its lines as even as wrapping at the spaces
    // allows: no word left alone on the last (as CSS's text-wrap: balance
    // does). fm is a FontMetrics in the text's font.
    function balanced(text, most, fm) {
        var total = fm.advanceWidth(text)
        if (total <= most)
            return Math.ceil(total) + 1
        var lines = Math.ceil(total / most)
        var space = fm.advanceWidth(" ")
        var words = text.split(" ").map(function (w) { return fm.advanceWidth(w) })
        for (var w = total / lines; w < most; w += 4) {
            var n = 1, line = 0
            for (var i = 0; i < words.length; i++) {
                var next = line === 0 ? words[i] : line + space + words[i]
                if (next > w && line > 0) {
                    n++
                    line = words[i]
                } else {
                    line = next
                }
            }
            if (n <= lines)
                return Math.min(most, Math.ceil(w) + 2)
        }
        return most
    }

    // A badge's colour by name (console.py's tile()).
    function tone(t) {
        return t === "sky" ? sky : t === "coral" ? coral : t === "muted" ? muted : text
    }
}
