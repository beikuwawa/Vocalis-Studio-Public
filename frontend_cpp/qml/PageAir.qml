import QtQuick
import QtQuick.Controls.Basic
import Vocalis 1.0

Flickable {
    id: pageScroll
    anchors.fill: parent
    clip: true
    flickableDirection: Flickable.VerticalFlick
    boundsBehavior: Flickable.StopAtBounds
    contentWidth: width
    contentHeight: Math.max(height, workbench.implicitHeight)
    interactive: contentHeight > height
    ScrollBar.vertical: VScrollBar {
        interactive: true
        hoverEnabled: true
        policy: pageScroll.contentHeight > pageScroll.height ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
        active: policy === ScrollBar.AlwaysOn
    }
    ProductionWorkbench {
        id: workbench
        width: pageScroll.width
        height: pageScroll.contentHeight
        controller: Shell.air
    }
}
