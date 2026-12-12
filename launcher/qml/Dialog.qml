// A question over everything: the screen
// under the ground's scrim, as behind the Options menu, and a raised panel
// in the middle with the question, a muted line on what it means, and its
// two buttons. Used for library actions, controller requests, system
// settings and a computer asking to pair (its name, where it asked from
// and the code, big, over the line).
//
// Every one has buttons you select: the action at the
// left, Cancel (or what stands for it) at the right; the focused one grows (info.focus "yes" or "no"), left and right move it, A presses
// it and B cancels. The focus
// starts on the action, or on Cancel where the action can't be taken back.
import QtQuick

Item {
    id: dlg
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.dialog
    readonly property string focusOn: info.focus || "yes"

    visible: shown

    ModalBackdrop {}

    ModalPanel {
        id: box
        objectName: "dialogBox"
        anchors.centerIn: parent
        // Make room for the entire development warning and key before PIN entry.
        width: (dlg.info.fingerprint ? 1224 : 928) * dlg.u + 2 * padding
        height: col.height + 2 * padding

        Column {
            id: col
            x: box.padding
            y: box.padding
            width: parent.width - 2 * box.padding

            Text {
                objectName: "dialogTitle"
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                textFormat: Text.PlainText
                text: dlg.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 48 * dlg.u
                font.letterSpacing: -0.48 * dlg.u
                lineHeightMode: Text.FixedHeight
                lineHeight: 52.8 * dlg.u
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
            // A computer asking to pair (kind "devpair", devmode.py): who it
            // is and where it asked from, then the code it's to be told,
            // the biggest thing here, on a raised panel.
            Item { width: 1; height: 20 * dlg.u; visible: who.text !== "" }
            Text {
                id: who
                objectName: "dialogWho"
                visible: text !== ""
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: dlg.info.who || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * dlg.u
            }
            Text {
                objectName: "dialogFrom"
                visible: text !== ""
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                elide: Text.ElideMiddle
                textFormat: Text.PlainText
                text: dlg.info.fingerprint || dlg.info.from || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * dlg.u
                fontSizeMode: dlg.info.fingerprint ? Text.HorizontalFit : Text.FixedSize
                minimumPixelSize: 18 * dlg.u
            }
            Item { width: 1; height: 28 * dlg.u; visible: code.visible }
            Rectangle {
                id: code
                objectName: "dialogCode"
                visible: (dlg.info.code || "") !== ""
                width: parent.width
                height: 176 * dlg.u
                radius: 24 * dlg.u
                color: Theme.raised2
                Text {
                    objectName: "dialogCodeDigits"
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: dlg.info.code || ""
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 120 * dlg.u
                    font.letterSpacing: 10 * dlg.u
                }
            }
            Item { width: 1; height: (code.visible ? 28 : 20) * dlg.u; visible: bodyBox.visible }
            Text {
                objectName: "dialogInstruction"
                visible: text !== ""
                width: parent.width
                height: 52 * dlg.u
                horizontalAlignment: Text.AlignHCenter
                textFormat: Text.PlainText
                text: dlg.info.instruction || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 30 * dlg.u
            }
            // Its lines balanced, as the pairing screen's subtitle: no
            // word left alone on the last one.
            Item {
                id: bodyBox
                width: parent.width
                height: body.height
                visible: body.text !== ""
                FontMetrics {
                    id: bodyFm
                    font: body.font
                }
                Text {
                    id: body
                    objectName: "dialogBody"
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: Theme.balanced(text, parent.width, bodyFm)
                    horizontalAlignment: Text.AlignHCenter
                    textFormat: Text.PlainText
                    text: dlg.info.body || ""
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 30 * dlg.u
                    lineHeightMode: Text.FixedHeight
                    lineHeight: 42 * dlg.u
                    wrapMode: Text.Wrap
                    maximumLineCount: 6
                    elide: Text.ElideRight
                }
            }
            Item { width: 1; height: 48 * dlg.u }
            Row {
                spacing: 24 * dlg.u
                Answer {
                    objectName: "dialogYes"
                    which: "yes"
                    text: dlg.info.yes || "Yes"
                }
                Answer {
                    objectName: "dialogNo"
                    which: "no"
                    text: dlg.info.no || "Cancel"
                }
            }
        }
    }


    // The buttons share the menu rows’ focus motion.
    component Answer: Ringed {
        id: a
        property string which
        property string text
        width: (col.width - 24 * dlg.u) / 2
        height: 84 * dlg.u
        focused: dlg.focusOn === which
        fill: focused ? Theme.accent : Theme.raised2

        Text {
            anchors.centerIn: parent
            width: Math.min(implicitWidth, a.width - 60 * dlg.u)
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: a.text
            color: parent.labelColor
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 30 * dlg.u
        }
    }
}
