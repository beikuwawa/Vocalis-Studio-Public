// 提示条
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: banner
    property string text: ""
    // "info" | "warn" | "danger"
    property string tone: "warn"

    readonly property color barColor: tone === "danger" ? Shell.theme.failure
                                       : tone === "warn" ? Shell.theme.warning
                                                         : Shell.theme.info
    readonly property color backColor: tone === "danger" ? Shell.theme.failureTint
                                        : tone === "warn" ? Shell.theme.warningBadgeBg
                                                          : Shell.theme.surfaceAlt
    readonly property color textColor: tone === "danger" ? Shell.theme.failure
                                        : tone === "warn" ? Shell.theme.warningBadgeText
                                                          : Shell.theme.textSecondary

    Layout.fillWidth: true
    visible: text !== ""
    implicitHeight: Math.max(label.implicitHeight + 16, 34)
    radius: Shell.theme.radiusMd
    color: backColor
    border.width: 1
    border.color: backColor

    Rectangle {
        x: 9
        y: 9
        width: 3
        height: Math.max(0, banner.height - 18)
        radius: 1.5
        color: banner.barColor
    }
    Text {
        id: label
        x: 20
        y: 8
        width: Math.max(0, banner.width - 32)
        text: banner.text
        textFormat: Text.PlainText
        color: banner.textColor
        font.pixelSize: Shell.theme.fontMicro
        wrapMode: Text.Wrap
        lineHeight: 1.45
    }
}
