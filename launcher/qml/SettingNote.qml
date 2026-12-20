// Secondary text is read with its setting, outside the focus highlight.
import QtQuick

Text {
    id: note
    property bool warning: false
    property real inset: 0
    readonly property real u: root.u

    visible: text !== ""
    topPadding: inset + (lineHeight - metrics.height) / 2
    textFormat: Text.PlainText
    wrapMode: Text.Wrap
    color: warning ? Theme.coral : Theme.muted
    font.family: Theme.sans
    font.weight: Theme.medium
    font.pixelSize: 26 * u
    lineHeightMode: Text.FixedHeight
    lineHeight: 36 * u

    FontMetrics {
        id: metrics
        font: note.font
    }
    function balancedWidth(limit) {
        return Math.min(limit, Theme.balanced(text, Math.max(1, limit), metrics))
    }
}
