import QtQuick

Item {
    required property var info
    readonly property real u: root.u
    readonly property bool flat: info.wallpaper === "flat"

    component Label: Text {
        textFormat: Text.PlainText
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 28 * root.u
        color: Theme.text
    }

    Rectangle {
        y: 19 * u
        width: parent.width
        height: 2 * u
        color: Theme.raised2
    }

    Item {
        objectName: "wallpaperStrength"
        visible: !flat
        x: 31 * u
        y: 39 * u
        width: parent.width - 2 * x
        height: 48 * u
        Label {
            id: name
            text: "Strength"
            anchors.verticalCenter: parent.verticalCenter
        }
        Label {
            objectName: "wallpaperPercent"
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: (info.strength || 0) + "%"
        }
        Item {
            anchors.left: name.right
            anchors.leftMargin: 24 * u
            anchors.right: parent.right
            anchors.rightMargin: 102 * u
            height: parent.height
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                width: 30 * u
                height: width
                rotation: 180
                path: Theme.icons.chevron
                color: Theme.muted
            }
            Rectangle {
                anchors.centerIn: parent
                width: parent.width - 86 * u
                height: 12 * u
                radius: height / 2
                color: Theme.raised2
                Rectangle {
                    height: parent.height
                    width: parent.width * (info.strength || 0) / 100
                    radius: parent.radius
                    color: Theme.accent
                }
            }
            Icon {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: 30 * u
                height: width
                path: Theme.icons.chevron
                color: Theme.muted
            }
        }
    }

    Row {
        anchors.horizontalCenter: parent.horizontalCenter
        y: (flat ? 74 : 118) * u
        spacing: 14 * u
        Glyph { label: info.apply || "" }
        Label { text: "Apply"; anchors.verticalCenter: parent.verticalCenter }
        Item { width: 36 * u; height: 1 }
        Glyph { label: info.cancel || "" }
        Label { text: "Cancel"; anchors.verticalCenter: parent.verticalCenter }
    }
}
