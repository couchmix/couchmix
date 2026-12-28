// The header holds Home, Library, Search, the clock, controllers, avatar and settings.
// Up from Continue Playing focuses Home. The avatar is the
// active profile's: its illustration. Who's playing
// hides the buttons: nobody's playing yet. In the first-time setup
// "Step 2 of 4" stands where the time and buttons are.
import QtQuick

Item {
    id: bar
    property string focused: ""  // "home", "library", "search", "controllers", "avatar", "gear" or ""
    required property string heading
    property bool buttons: true
    readonly property string step: backend.header.step || ""
    readonly property bool inSetup: backend.header.setup === true
    // The console's time zone: the clock is drawn again as soon as it
    // changes (Qt reads /etc/localtime afresh), not at the next minute.
    readonly property string zone: backend.header.zone || ""
    readonly property var battery: backend.header.battery || null
    readonly property int padCount: backend.header.pads || 0
    readonly property real u: root.u
    property bool toastVisible: false
    readonly property real logoRight: x + brand.x + brand.width
    readonly property real clockLeft: x + rightGroup.x
    readonly property bool motion: visible && root.live
    // Profile and Settings share the space for one expanded label.
    readonly property string expanded: focused || (heading === "Profile" ? "avatar"
                                                : heading === "Settings" ? "gear" : "")
    property real rightExpansion: expanded === "avatar" || expanded === "gear" ? 1 : 0
    property real gearShare: 0
    onExpandedChanged: {
        if (expanded === "avatar" || expanded === "gear")
            gearShare = expanded === "gear" ? 1 : 0
    }
    Behavior on gearShare { NavSlide {} }
    Behavior on rightExpansion { NavSlide {} }
    component NavSlide: NumberAnimation {
        duration: bar.motion ? 180 : 0
        easing.type: Easing.InOutCubic
    }

    onZoneChanged: clock.tick()

    x: root.pageMargin
    y: 48 * u
    width: parent.width - 2 * root.pageMargin
    height: 64 * u

    Text {
        objectName: "setupStep"
        visible: bar.step !== ""
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        textFormat: Text.PlainText
        text: bar.step
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 28 * bar.u
    }

    Image {
        id: brand
        objectName: "wordmark"
        anchors.verticalCenter: parent.verticalCenter
        anchors.alignWhenCentered: false
        width: 304 * bar.u
        height: width * 60 / 292
        source: Theme.light ? "../assets/brand/couchmix-emerald.png" : "../assets/brand/couchmix-lilac.png"
        Accessible.name: "Couchmix"
    }

    // The current page stays marked when focus moves to a different tab.
    component Tab: Rectangle {
        id: tab
        required property string title
        required property string key
        readonly property bool current: bar.heading === title
        readonly property bool on: bar.focused === key
        Accessible.role: Accessible.Button
        Accessible.name: title
        Accessible.selected: current
        z: on ? 2 : 0
        width: label.implicitWidth + 52 * bar.u
        height: 64 * bar.u
        radius: height / 2
        color: on ? Theme.accent : current ? Theme.text : "transparent"
        transform: FocusLift {
            item: tab
            selected: tab.on
            gain: 0
            pulseGain: root.focusPulseAmount * 1.35
        }
        Text {
            id: label
            anchors.centerIn: parent
            text: tab.title
            textFormat: Text.PlainText
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * bar.u
            font.letterSpacing: -0.7 * bar.u
            color: tab.on ? Theme.accentInk : tab.current ? Theme.ground : Theme.text
        }
    }

    Row {
        objectName: "pageTabs"
        visible: bar.buttons && !bar.inSetup && !bar.step && bar.heading !== "" && !bar.toastVisible
        anchors.verticalCenter: parent.verticalCenter
        // On handhelds leave space for the battery, parental lock and clock.
        x: Math.min((bar.width - width) / 2, rightGroup.x - width - 28 * bar.u)
        spacing: 8 * bar.u
        Tab { objectName: "homeTab"; title: "Home"; key: "home" }
        Tab { objectName: "library"; title: "Library"; key: "library" }
        Tab {
            objectName: "searchTab"
            visible: !backend.header.restricted
            title: "Search"
            key: "search"
        }
    }

    Row {
        id: rightGroup
        visible: !bar.inSetup && bar.step === ""
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        spacing: 28 * bar.u

        Icon {
            objectName: "restrictionsLifted"
            visible: backend.header.unlocked === true
            Accessible.name: "Restrictions temporarily lifted"
            anchors.verticalCenter: parent.verticalCenter
            width: 42 * bar.u
            height: width
            color: Theme.accent
            path: "M7 11V7a4.5 4.5 0 0 1 9-1M5 11h14v10H5zM12 15v2"
        }

        Row {
            id: batteryBadge
            objectName: "batteryBadge"
            visible: bar.battery !== null
            anchors.verticalCenter: parent.verticalCenter
            spacing: 10 * bar.u

            Item {
                width: 36 * bar.u
                height: 20 * bar.u
                anchors.verticalCenter: parent.verticalCenter
                readonly property color tint: bar.battery && bar.battery.low ? Theme.coral : Theme.text
                readonly property real level: bar.battery ? Math.max(0, Math.min(1, bar.battery.percent / 100)) : 0

                Rectangle {
                    id: batShell
                    x: 0
                    y: 0
                    width: 32 * bar.u
                    height: 20 * bar.u
                    radius: 4 * bar.u
                    color: "transparent"
                    border.width: 2 * bar.u
                    border.color: parent.tint

                    Rectangle {
                        x: 4 * bar.u
                        y: 4 * bar.u
                        height: parent.height - 8 * bar.u
                        width: Math.max(parent.parent.level > 0 ? 2 * bar.u : 0,
                                        (parent.width - 8 * bar.u) * parent.parent.level)
                        radius: 1.5 * bar.u
                        color: bar.battery && bar.battery.low ? Theme.coral
                             : bar.battery && bar.battery.charging ? Theme.accent
                             : Theme.text
                    }
                }
                Rectangle {
                    x: batShell.width + 1 * bar.u
                    anchors.verticalCenter: batShell.verticalCenter
                    width: 3 * bar.u
                    height: 8 * bar.u
                    radius: 1.5 * bar.u
                    color: parent.tint
                }
            }

            Icon {
                objectName: "batteryCharging"
                visible: Boolean(bar.battery && bar.battery.charging)
                anchors.verticalCenter: parent.verticalCenter
                width: 22 * bar.u
                height: 22 * bar.u
                path: "M13 3L5 14h6l-1 7 8-11h-6l1-7"
                color: Theme.accent
                stroke: 2
            }

            Text {
                objectName: "batteryText"
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: bar.battery ? (bar.battery.percent + "%") : ""
                color: bar.battery && bar.battery.low ? Theme.coral : Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * bar.u
            }
        }

        Text {
            id: clock
            objectName: "clock"
            // Reserve the wider label while focus moves between Profile and Settings.
            rightPadding: bar.rightExpansion
                * Math.max(playerButton.extraWidth, settingsButton.extraWidth)
                - playerButton.extraWidth * playerButton.expansion
                - settingsButton.extraWidth * settingsButton.expansion
            anchors.verticalCenter: parent.verticalCenter
            textFormat: Text.PlainText
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * bar.u

            TextMetrics { id: clockMetrics; font: clock.font; text: clock.text }

            function tick() {
                const now = new Date()
                backend.setLocalHour(Number(Qt.formatTime(now, "HH")))
                text = Qt.formatTime(now, "h:mm AP")
                // Wake again at the next minute, not before.
                minute.interval = 60000 - (now.getSeconds() * 1000 + now.getMilliseconds()) + 50
            }

            Component.onCompleted: tick()
            // Not while a game is in front, or the screen sleeps: nothing
            // is drawn then, and nothing should wake.
            Timer {
                id: minute
                running: (root.screens || root.look === "launching") && !root.frozen && !root.asleep
                repeat: true  // a new interval each time: to the next minute
                onTriggered: clock.tick()
                onRunningChanged: if (running) clock.tick()
            }
        }

        Item {
            id: controllersButton
            objectName: "controllers"
            readonly property bool on: bar.focused === "controllers"
            readonly property bool current: bar.heading === "Controllers"
            readonly property bool activePill: on || current
            readonly property int count: bar.padCount
            readonly property bool hasBadge: count > 0
            readonly property real iconInk: 34 * bar.u
            readonly property real badgeWidth: hasBadge ? Math.max(30 * bar.u, countLabel.implicitWidth + 14 * bar.u) : 0
            readonly property real badgeGap: hasBadge ? 6 * bar.u : 0
            readonly property color ink: on ? Theme.accentInk : Theme.ground
            visible: bar.buttons
            Accessible.role: Accessible.Button
            Accessible.name: "Controllers, " + count + " connected"
            Accessible.selected: current
            anchors.verticalCenter: parent.verticalCenter
            width: hasBadge ? (24 * bar.u + iconInk + badgeGap + badgeWidth) : 64 * bar.u
            height: 64 * bar.u

            Item {
                id: controllersVisual
                anchors.fill: parent
                z: controllersButton.on ? 2 : 0
                transform: FocusLift {
                    item: controllersVisual
                    selected: controllersButton.on
                    gain: 0
                    pulseGain: root.focusPulseAmount * 1.35
                }

                Rectangle {
                    anchors.fill: parent
                    radius: height / 2
                    color: controllersButton.on ? Theme.accent : Theme.text
                    opacity: controllersButton.activePill ? 1 : 0
                }

                Row {
                    anchors.centerIn: parent
                    spacing: controllersButton.badgeGap

                    Item {
                        width: controllersButton.iconInk
                        height: controllersButton.iconInk
                        anchors.verticalCenter: parent.verticalCenter
                        Icon {
                            anchors.centerIn: parent
                            width: 80 * bar.u
                            height: width
                            scale: 0.5
                            path: Theme.icons.pad
                            stroke: 1.6
                            color: controllersButton.activePill ? controllersButton.ink
                                 : (controllersButton.count === 0 ? Theme.muted : Theme.text)
                        }
                    }

                    Rectangle {
                        id: padBadge
                        objectName: "controllersBadge"
                        visible: controllersButton.hasBadge
                        anchors.verticalCenter: parent.verticalCenter
                        width: controllersButton.badgeWidth
                        height: 30 * bar.u
                        radius: height / 2
                        color: controllersButton.activePill ? Qt.alpha(controllersButton.ink, 0.16)
                             : controllersButton.count >= 2 ? Theme.accent : Theme.raised2
                        Text {
                            id: countLabel
                            objectName: "controllersCount"
                            anchors.centerIn: parent
                            text: String(controllersButton.count)
                            textFormat: Text.PlainText
                            font.family: Theme.sans
                            font.weight: Theme.bold
                            font.pixelSize: 22 * bar.u
                            color: controllersButton.activePill ? controllersButton.ink
                                 : controllersButton.count >= 2 ? Theme.accentInk : Theme.text
                        }
                    }
                }
            }
        }

        HeaderButton {
            id: playerButton
            expansion: bar.rightExpansion * (1 - bar.gearShare)
            objectName: "avatar"
            on: bar.focused === "avatar"
            title: "Profile"
            avatar: true
        }

        HeaderButton {
            id: settingsButton
            expansion: bar.rightExpansion * bar.gearShare
            objectName: "gear"
            on: bar.focused === "gear"
            title: "Settings"
            path: Theme.icons.gear
        }
    }

    component HeaderButton: Item {
        id: btn
        required property string title
        required property bool on
        required property real expansion
        readonly property color ink: on ? Theme.accentInk : Theme.ground
        property string path: ""
        property bool avatar: false
        visible: bar.buttons
        Accessible.role: Accessible.Button
        Accessible.name: title
        anchors.verticalCenter: parent.verticalCenter
        height: 64 * bar.u
        readonly property real inset: 20 * bar.u
        readonly property real iconInk: (avatar ? 44 : 34) * bar.u
        // Center circular icons in the pill's rounded end.
        readonly property real leadingInset: (height - iconInk) / 2
        readonly property real extraWidth: leadingInset + inset + iconInk + 12 * bar.u
                                           + metrics.tightBoundingRect.width - 56 * bar.u
        width: 56 * bar.u + expansion * extraWidth
        TextMetrics { id: metrics; font: label.font; text: btn.title }
        TextMetrics { id: capital; font: label.font; text: "H" }

        Item {
            id: visual
            anchors.fill: parent
            z: btn.on ? 2 : 0
            transform: FocusLift {
                item: visual
                selected: btn.on
                gain: 0
                pulseGain: root.focusPulseAmount * 1.35
            }

            Rectangle {
                anchors.fill: parent
                radius: height / 2
                color: btn.on ? Theme.accent : Theme.text
                opacity: btn.expansion
            }

            Item {
                id: emblem
                x: (btn.leadingInset - (width - btn.iconInk) / 2) * btn.expansion
                anchors.verticalCenter: parent.verticalCenter
                width: (56 - (btn.avatar ? 12 * btn.expansion : 0)) * bar.u
                height: width
                Icon {
                    anchors.centerIn: parent
                    visible: !btn.avatar
                    width: 80 * bar.u
                    height: width
                    scale: 0.5
                    path: btn.path
                    stroke: 1.6
                    color: btn.expansion > 0.5 ? btn.ink : Theme.text
                }
                Loader {
                    anchors.fill: parent
                    active: btn.avatar
                    sourceComponent: Rectangle {
                        radius: width / 2
                        color: backend.header.art ? "transparent" : Theme.raised2

                        Avatar {
                            objectName: "headerAvatar"
                            // Scale one texture as the profile pill expands.
                            anchors.centerIn: parent
                            anchors.alignWhenCentered: false
                            width: 56 * bar.u
                            scale: parent.width / width
                            art: backend.header.art || ""
                            guest: backend.header.guest === true
                        }
                        Text {
                            objectName: "avatarInitial"
                            textFormat: Text.PlainText
                            anchors.centerIn: parent
                            visible: !backend.header.art && !backend.header.guest
                            text: backend.header.initial || ""
                            color: Theme.text
                            font.family: Theme.sans
                            font.weight: Theme.bold
                            font.pixelSize: 28 * bar.u
                        }
                    }
                }
            }

            Item {
                x: emblem.x + (emblem.width + btn.iconInk) / 2 + 12 * bar.u
                width: Math.max(0, btn.width - x)
                height: parent.height
                clip: true
                // Reveal the whole word once it fits, including on a mid-slide reversal.
                readonly property real trailingSpace: width - metrics.tightBoundingRect.width
                opacity: Math.max(0, Math.min(1, (trailingSpace - btn.inset / 2) / (btn.inset / 2)))
                Text {
                    id: label
                    x: -metrics.tightBoundingRect.x
                    // Align the capitals with the icon. Descenders hang below the shared baseline.
                    y: Math.round((parent.height + capital.tightBoundingRect.height) / 2 - baselineOffset)
                    text: btn.title
                    textFormat: Text.PlainText
                    color: btn.ink
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 30 * bar.u
                }
            }
        }
    }
}
