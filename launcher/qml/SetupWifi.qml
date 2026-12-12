// The first-time setup's Wi-Fi step, laid out as the
// pairing screen (Pairing.qml): centred, 960 px wide, the title, what to
// do, then the networks nearby on one raised panel (80 px rows, 2 px of
// ground between them), strongest first, each with its signal, a lock
// when it's secured and Saved when the console knows it. Four networks
// show at a time, scrolling past that and saying which, and the last row
// is always Set up Wi-Fi later. The focused row
// enlarges like a Settings row. The top bar says the step.
//
// The Wi-Fi country uses the same page: while it's being
// found, only Set up Wi-Fi later, and "Finding Wi-Fi..." under it; when no
// network says it, "Choose your country" over the countries, plain rows
// (no signal, no lock) four at a time, as the networks are.
import QtQuick

Fader {
    id: sw

    readonly property real u: root.u
    readonly property var info: backend.setupwifi
    readonly property var rows: info.rows || []
    readonly property real rowH: 80 * u

    TaskPane {
        objectName: "setupWifiPage"

        Item {
            width: parent.width
            height: 70.4 * sw.u
            Text {
                objectName: "setupWifiTitle"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: sw.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * sw.u
                font.letterSpacing: -0.64 * sw.u
            }
        }

        Item { width: 1; height: 24 * sw.u }

        Item {
            width: parent.width
            height: line.lineCount * 44.8 * sw.u
            FontMetrics {
                id: fm
                font: line.font
            }
            Text {
                id: line
                anchors.horizontalCenter: parent.horizontalCenter
                y: (44.8 * sw.u - fm.height) / 2
                width: Theme.balanced(text, 820 * sw.u, fm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 44.8 * sw.u
                textFormat: Text.PlainText
                text: sw.info.line || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * sw.u
            }
        }

        // How far the list has scrolled, right-aligned over it.
        Item {
            width: parent.width
            height: 40 * sw.u
            Text {
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 6 * sw.u
                textFormat: Text.PlainText
                text: sw.info.more || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * sw.u
            }
        }

        Item {
            width: parent.width
            height: list.height

            Rectangle {
                anchors.fill: parent
                radius: 24 * sw.u
                color: Theme.raised
            }

            Column {
                id: list
                objectName: "setupWifiRows"
                width: parent.width
                spacing: 2 * sw.u

                Repeater {
                    model: sw.rows
                    delegate: Ringed {
                        id: row
                        required property int index
                        required property var modelData
                        // No signal or lock: Set up Wi-Fi later, and a country.
                        readonly property bool plain: modelData.plain === true
                        objectName: "setupWifiRow"
                        width: list.width
                        height: sw.rowH
                        z: focused ? 1 : 0
                        focused: !root.modalOpen && modelData.focused === true
                        fill: focused ? Theme.accent : "transparent"

                        Rectangle {
                            visible: row.index > 0
                            z: -1
                            y: -2 * sw.u
                            width: parent.width
                            height: 2 * sw.u
                            color: Theme.ground
                        }
                        Icon {
                            visible: !row.plain
                            x: fan.x
                            y: fan.y
                            width: fan.width
                            height: fan.height
                            opacity: 0.3
                            path: visible ? Theme.icons.wifi4 : ""
                            color: row.labelColor
                            stroke: 1.9
                        }
                        Icon {
                            id: fan
                            visible: !row.plain && row.modelData.signal > 0
                            x: 32 * sw.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: 44 * sw.u
                            height: width
                            path: visible ? Theme.icons["wifi" + Math.min(4, row.modelData.signal)] : ""
                            color: row.labelColor
                            stroke: 1.9
                        }
                        Text {
                            id: name
                            x: row.plain ? 32 * sw.u : fan.x + fan.width + 20 * sw.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(implicitWidth, row.width - x - 32 * sw.u - detail.implicitWidth
                                            - 24 * sw.u - (lock.visible ? lock.width + 14 * sw.u : 0))
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: row.modelData.label
                            color: row.labelColor
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 30 * sw.u
                        }
                        Icon {
                            id: lock
                            visible: row.modelData.lock === true
                            x: name.x + name.width + 14 * sw.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: 28 * sw.u
                            height: width
                            path: visible ? Theme.icons.lock : ""
                            color: row.focused ? Theme.accentInk : Theme.muted
                            stroke: 2
                        }
                        Text {
                            id: detail
                            anchors.right: parent.right
                            anchors.rightMargin: 32 * sw.u
                            anchors.verticalCenter: parent.verticalCenter
                            textFormat: Text.PlainText
                            text: row.modelData.detail || ""
                            color: row.focused ? Theme.accentInk : Theme.muted
                            font.family: Theme.sans
                            font.weight: Theme.medium
                            font.pixelSize: 28 * sw.u
                        }
                    }
                }
            }
        }

        // Still looking, or what's wrong.
        Text {
            objectName: "setupWifiStatus"
            visible: text !== ""
            width: parent.width
            topPadding: 24 * sw.u
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: sw.info.status || ""
            color: sw.info.tone === "bad" ? Theme.coral : Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * sw.u
        }
    }
}
