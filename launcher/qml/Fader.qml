// A screen that fades in when it becomes the active one. Fades only while
// the content is on screen; otherwise it switches at once.
import QtQuick

Item {
    property bool active
    // Snap the tail of the ease-out curve to 1: Qt's software renderer compares
    // node opacity with float qFuzzyCompare (1e-5), so a penultimate frame in
    // (0.99999, 1) drops the final 1.0 update and leaves the screen translucent.
    property real fadeProgress: active ? 1 : 0

    opacity: fadeProgress > 0.999 ? 1 : fadeProgress
    visible: opacity > 0
    Behavior on fadeProgress {
        enabled: root.live
        NumberAnimation {
            duration: root.fade
            easing.type: Easing.OutCubic
            onRunningChanged: backend.anim("screen", running)
        }
    }
}
