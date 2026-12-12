import QtQuick

Fader {
    id: test
    readonly property real u: root.u
    readonly property var info: backend.padtest
    readonly property var labels: info.labels || ({})
    readonly property color edge: Theme.light ? "#938878" : "#626368"

    Item {
        id: page
        objectName: "testPage"
        width: 1560 * test.u
        height: 540 * test.u
        anchors.centerIn: parent

        Column {
            width: 540 * test.u
            spacing: 12 * test.u
            Text {
                objectName: "testTitle"
                textFormat: Text.PlainText
                text: test.info.title || ""
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 60 * test.u
                color: Theme.text
            }
            Text {
                objectName: "testLine"
                textFormat: Text.PlainText
                text: test.info.line || ""
                width: parent.width
                elide: Text.ElideRight
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 30 * test.u
                color: Theme.text
            }
        }

        Column {
            id: metrics
            y: 185 * test.u
            width: 470 * test.u
            spacing: 25 * test.u
            Pressure { name: "lt"; level: test.info.lt || 0 }
            Pressure { name: "rt"; level: test.info.rt || 0 }
            Text {
                objectName: "testMotors"
                textFormat: Text.PlainText
                text: test.info.motors || ""
                width: parent.width
                wrapMode: Text.WordWrap
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 25 * test.u
                color: Theme.text
            }
        }

        Loader {
            objectName: "testPad"
            active: test.visible
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            width: 920 * test.u
            height: 540 * test.u
            sourceComponent: Item {
                ControllerDiagram {
                    state: test.info
                    scale: parent.width / width
                    transformOrigin: Item.TopLeft
                }
            }
        }

        Row {
            id: hold
            objectName: "testHold"
            readonly property var info: test.info.hold || ({})
            readonly property bool held: info.held === true
            anchors.top: metrics.bottom
            anchors.topMargin: 25 * test.u
            visible: held
            height: 84 * test.u
            spacing: 16 * test.u

            Text {
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: hold.info.before || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * test.u
            }
            Item {
                anchors.verticalCenter: parent.verticalCenter
                width: 72 * test.u
                height: width

                Canvas {
                    id: ring
                    objectName: "testHoldRing"
                    property real progress: 0
                    anchors.fill: parent
                    antialiasing: true
                    onProgressChanged: requestPaint()
                    onWidthChanged: requestPaint()
                    onPaint: {
                        const ctx = getContext("2d")
                        ctx.reset()
                        const w = 5 * test.u, r = width / 2 - w / 2
                        ctx.lineWidth = w
                        ctx.lineCap = "round"
                        ctx.strokeStyle = Theme.raised2
                        ctx.beginPath()
                        ctx.arc(width / 2, height / 2, r, 0, 2 * Math.PI)
                        ctx.stroke()
                        if (progress > 0) {
                            ctx.strokeStyle = Theme.accent
                            ctx.beginPath()
                            ctx.arc(width / 2, height / 2, r, -Math.PI / 2, -Math.PI / 2 + 2 * Math.PI * progress)
                            ctx.stroke()
                        }
                    }
                    // Filling while B is held; empty again the moment it's
                    // let go.
                    NumberAnimation {
                        id: fill
                        target: ring
                        property: "progress"
                        from: 0
                        to: 1
                        duration: hold.info.ms || 2000
                        onRunningChanged: backend.anim("hold", running)
                    }
                    Connections {
                        target: hold
                        function onHeldChanged() {
                            fill.stop()
                            ring.progress = 0
                            if (hold.held && test.active && root.live)
                                fill.start()
                        }
                    }
                    Connections {
                        target: root
                        function onLiveChanged() {
                            if (!root.live) {
                                fill.stop()
                                ring.progress = 0
                            }
                        }
                    }
                    Connections {
                        target: test
                        function onActiveChanged() {
                            if (!test.active) {
                                fill.stop()
                                ring.progress = 0
                            }
                        }
                    }
                    Component.onDestruction: if (fill.running) backend.anim("hold", false)
                }
                Glyph {
                    anchors.centerIn: parent
                    label: hold.info.button || "B"
                }
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: hold.info.after || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * test.u
            }
        }
    }

    component Pressure: Item {
        id: pressure
        property string name
        property real level
        width: parent.width
        height: 52 * test.u
        Text {
            textFormat: Text.PlainText
            text: test.labels[pressure.name] || ""
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 24 * test.u
            color: Theme.text
        }
        Text {
            anchors.right: parent.right
            textFormat: Text.PlainText
            text: Math.round(pressure.level * 100) + "%"
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 24 * test.u
            color: Theme.text
        }
        Rectangle {
            width: parent.width
            height: 9 * test.u
            anchors.bottom: parent.bottom
            radius: height / 2
            color: test.edge
            Rectangle {
                width: parent.width * pressure.level
                height: parent.height
                radius: parent.radius
                color: Theme.accent
            }
        }
    }
}
