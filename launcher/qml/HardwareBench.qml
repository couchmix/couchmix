// Static hardware performance check screen (first-boot setup, pre-Home
// hardware change check, and Settings -> About -> Re-run performance test).
// Deliberately contains zero animations while running so Qt Quick stays idle
// and does not compete with couchmix-hw-bench for GPU or CPU time.
import QtQuick

Fader {
    id: bench

    readonly property real u: root.u
    readonly property var info: backend.hwbench
    readonly property var cards: info.cards || []
    readonly property var buttons: info.buttons || []
    readonly property bool bad: info.tone === "bad"
    readonly property bool running: info.state === "running"
    readonly property string subtitleText: info.subtitle || ""
    readonly property string tierSummary: info.tierSummary || ""

    function cardColor(kind) {
        if (kind === "gpu")
            return Theme.light ? "#1D5BFF" : "#7AB4FF"
        if (kind === "cpu")
            return Theme.light ? "#0FA866" : "#65E8A8"
        return Theme.light ? "#D93B7A" : "#FF8EB8"
    }

    function cardIcon(kind) {
        if (kind === "gpu")
            return Theme.icons.gpu
        if (kind === "cpu")
            return Theme.icons.cpu
        return Theme.icons.memory
    }

    TaskPane {
        objectName: "hwbenchPage"
        centered: true

        // Hero badge: calm gauge emblem while measuring, coral alert when interrupted.
        Rectangle {
            objectName: "hwbenchBadge"
            visible: bench.running || bench.bad
            anchors.horizontalCenter: parent.horizontalCenter
            width: 88 * bench.u
            height: 88 * bench.u
            radius: 26 * bench.u
            color: Qt.alpha(bench.bad ? Theme.coral : Theme.accent, Theme.light ? 0.12 : 0.16)
            border.width: 1.5 * bench.u
            border.color: Qt.alpha(bench.bad ? Theme.coral : Theme.accent, Theme.light ? 0.24 : 0.30)

            Icon {
                anchors.centerIn: parent
                width: 46 * bench.u
                height: width
                path: bench.bad ? Theme.icons.bad : Theme.icons.gauge
                color: bench.bad ? Theme.coral : Theme.accent
                stroke: 2.0
            }
        }

        Item { width: 1; height: 24 * bench.u }

        Item {
            width: parent.width
            height: 68 * bench.u
            Text {
                objectName: "hwbenchTitle"
                anchors.centerIn: parent
                width: Math.min(implicitWidth, parent.width)
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: bench.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 60 * bench.u
                font.letterSpacing: -0.6 * bench.u
            }
        }

        Item { width: 1; height: 14 * bench.u; visible: bench.subtitleText !== "" }

        Item {
            visible: bench.subtitleText !== ""
            width: parent.width
            height: subtitle.lineCount * 42 * bench.u
            FontMetrics {
                id: subtitleFm
                font: subtitle.font
            }
            Text {
                id: subtitle
                objectName: "hwbenchSubtitle"
                anchors.horizontalCenter: parent.horizontalCenter
                y: (42 * bench.u - subtitleFm.height) / 2
                width: Theme.balanced(text, 800 * bench.u, subtitleFm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 42 * bench.u
                textFormat: Text.PlainText
                text: bench.subtitleText
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 30 * bench.u
            }
        }

        // Running view: three calm hardware cards showing this console's specs.
        Item { width: 1; height: 44 * bench.u; visible: bench.cards.length > 0 }

        Row {
            visible: bench.cards.length > 0
            width: parent.width
            spacing: 21 * bench.u
            Repeater {
                model: bench.cards
                delegate: Rectangle {
                    id: card
                    required property var modelData
                    readonly property color tint: bench.cardColor(modelData.kind)
                    objectName: "hwbenchCard"
                    width: 306 * bench.u
                    height: 222 * bench.u
                    radius: 24 * bench.u
                    color: Theme.raised
                    border.width: 1.5 * bench.u
                    border.color: Qt.alpha(Theme.text, Theme.light ? 0.06 : 0.08)

                    Rectangle {
                        x: 26 * bench.u
                        y: 26 * bench.u
                        width: 54 * bench.u
                        height: 54 * bench.u
                        radius: 16 * bench.u
                        color: Qt.alpha(card.tint, Theme.light ? 0.12 : 0.16)
                        border.width: 1 * bench.u
                        border.color: Qt.alpha(card.tint, Theme.light ? 0.20 : 0.26)

                        Icon {
                            anchors.centerIn: parent
                            width: 28 * bench.u
                            height: width
                            path: bench.cardIcon(card.modelData.kind)
                            color: card.tint
                            stroke: 1.9
                        }
                    }

                    Column {
                        x: 26 * bench.u
                        anchors.bottom: parent.bottom
                        anchors.bottomMargin: 26 * bench.u
                        width: parent.width - 52 * bench.u
                        spacing: 4 * bench.u

                        Text {
                            width: parent.width
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: card.modelData.label || ""
                            color: Theme.muted
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 20 * bench.u
                        }

                        Text {
                            width: parent.width
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: card.modelData.value || ""
                            color: Theme.text
                            font.family: Theme.sans
                            font.weight: Theme.bold
                            font.pixelSize: 26 * bench.u
                            font.letterSpacing: -0.25 * bench.u
                        }

                        Text {
                            width: parent.width
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: card.modelData.detail || ""
                            color: Theme.muted
                            font.family: Theme.sans
                            font.weight: Theme.medium
                            font.pixelSize: 21 * bench.u
                        }
                    }
                }
            }
        }

        // Running view: quiet centered timing capsule beneath the hardware cards.
        Item { width: 1; height: 36 * bench.u; visible: bench.cards.length > 0 }

        Rectangle {
            objectName: "hwbenchRow"
            visible: bench.cards.length > 0
            anchors.horizontalCenter: parent.horizontalCenter
            width: Math.min(parent.width, runningRow.implicitWidth + 56 * bench.u)
            height: 60 * bench.u
            radius: 30 * bench.u
            color: Theme.raised
            border.width: 1.5 * bench.u
            border.color: Qt.alpha(Theme.text, Theme.light ? 0.06 : 0.08)

            Row {
                id: runningRow
                anchors.centerIn: parent
                spacing: 12 * bench.u

                Icon {
                    anchors.verticalCenter: parent.verticalCenter
                    width: 24 * bench.u
                    height: width
                    path: Theme.icons.clock
                    color: Theme.muted
                    stroke: 2.0
                }

                Text {
                    objectName: "hwbenchLine"
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: bench.info.line || ""
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 24 * bench.u
                }
            }
        }

        // Warning / error view: focused diagnostic panel with optional measured tier pill.
        Item { width: 1; height: 40 * bench.u; visible: bench.bad }

        Rectangle {
            objectName: "hwbenchErrorRow"
            visible: bench.bad
            width: parent.width
            height: Math.max(112 * bench.u, errorCol.implicitHeight + 56 * bench.u)
            radius: 24 * bench.u
            color: Theme.raised
            border.width: 1.5 * bench.u
            border.color: Qt.alpha(Theme.coral, Theme.light ? 0.26 : 0.36)

            Column {
                id: errorCol
                anchors.centerIn: parent
                width: parent.width - 72 * bench.u
                spacing: 18 * bench.u

                Text {
                    objectName: "hwbenchErrorLine"
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    text: bench.info.line || ""
                    color: Theme.coral
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 28 * bench.u
                    lineHeight: 1.35
                }

                Rectangle {
                    visible: bench.tierSummary !== ""
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: tierText.implicitWidth + 40 * bench.u
                    height: 46 * bench.u
                    radius: 23 * bench.u
                    color: Theme.raised2

                    Text {
                        id: tierText
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: "Measured: " + bench.tierSummary
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 23 * bench.u
                    }
                }
            }
        }

        Item { width: 1; height: 52 * bench.u; visible: bench.buttons.length > 0 }

        Row {
            visible: bench.buttons.length > 0
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 24 * bench.u
            Repeater {
                model: bench.buttons
                delegate: Ringed {
                    required property int index
                    required property var modelData
                    objectName: "hwbenchButton"
                    width: 360 * bench.u
                    height: 84 * bench.u
                    focused: !root.modalOpen && index === (bench.info.focus || 0)
                    fill: focused ? Theme.accent : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * bench.u
                    }
                }
            }
        }
    }
}
