import QtQuick
import org.kde.layershell 1.0 as Shell

Window {
    transientParent: null
    flags: Qt.FramelessWindowHint | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
    Shell.Window.scope: "couchmix-dim"
    Shell.Window.layer: Shell.Window.LayerOverlay
    Shell.Window.anchors: Shell.Window.AnchorTop | Shell.Window.AnchorBottom
                          | Shell.Window.AnchorLeft | Shell.Window.AnchorRight
    Shell.Window.exclusionZone: -1
    Shell.Window.keyboardInteractivity: Shell.Window.KeyboardInteractivityNone
    width: Screen.width
    height: Screen.height
    color: "transparent"
    visible: true
    onScreenChanged: gameDim.moved()

    Rectangle {
        anchors.fill: parent
        color: "black"
        opacity: gameDim.shade
    }
}
