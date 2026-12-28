// Match the launcher's toast position. Keep the width fixed as the
// player holds a key so labwc never has to resize the surface between steps.
import QtQuick
import org.kde.layershell 1.0 as Shell

Window {
    id: overlay
    readonly property real u: Math.min(Screen.width / 1920, Screen.height / 1080)
    transientParent: null
    flags: Qt.FramelessWindowHint | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
    Shell.Window.scope: "couchmix-volume"
    Shell.Window.layer: Shell.Window.LayerOverlay
    Shell.Window.anchors: Shell.Window.AnchorTop
    Shell.Window.margins.top: Math.round(80 * u - height / 2)
    Shell.Window.exclusionZone: -1
    Shell.Window.keyboardInteractivity: Shell.Window.KeyboardInteractivityNone
    width: indicator.implicitWidth
    height: indicator.implicitHeight
    color: "transparent"
    visible: true

    VolumeIndicator {
        id: indicator
        u: overlay.u
        volume: backend.gameVolume
    }
}
