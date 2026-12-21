// 页头（参考 3.2）：面包屑/项目 → 标题 → 副标题；右侧状态 + ghost + 暖黄主操作。
// 每页只放一个主操作；其它动作保持 FxButton。零 JS：只做绑定转发。
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

RowLayout {
    id: header
    property string kicker: ""
    property string title: ""
    property string subtitle: ""
    property string status: ""
    property string stageText: ""
    property string secondaryLabel: ""
    property bool secondaryEnabled: true
    property string primaryLabel: ""
    property bool primaryEnabled: true
    property string primaryObjectName: ""
    property string secondaryObjectName: ""
    // 参考 3.2：自动保存时间（无真实数据时留空即不显示）+ 失败态预览开关。
    property string metaLabel: ""
    property string previewLabel: ""
    // 每页的开关各自命名：保活 Loader 会让同名 objectName 在 findChild 里互相遮蔽。
    property string previewObjectName: "failurePreviewSwitch"
    property bool previewChecked: false
    property bool previewVisible: false
    // 标题后 10px 状态 badge（默认关闭，其它页零影响）；窄窗落到副行末尾
    property string badgeText: ""
    property string badgeObjectName: ""
    // 页头最左「← 工作流」返回链接（默认关闭，其它页零影响）
    property string backLabel: ""
    property string backObjectName: ""

    signal secondaryTriggered()
    signal primaryTriggered()
    signal previewToggled(bool on)
    signal backTriggered()

    Layout.fillWidth: true
    spacing: Shell.theme.spaceMd

    // ← 工作流 | 分隔线（与 07 校验页同款 12px/600、hover 橙）
    Item {
        visible: header.backLabel !== ""
        objectName: visible ? header.backObjectName : ""
        Layout.preferredWidth: backLabelText.implicitWidth
        Layout.preferredHeight: 24
        Layout.alignment: Qt.AlignVCenter
        Text {
            id: backLabelText
            anchors.centerIn: parent
            text: header.backLabel
            textFormat: Text.PlainText
            color: backHover.hovered ? Shell.theme.accentText : Shell.theme.textSecondary
            font.pixelSize: 12
            font.weight: Font.DemiBold
        }
        HoverHandler { id: backHover }
        MouseArea {
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            onClicked: header.backTriggered()
        }
    }
    Rectangle {
        visible: header.backLabel !== ""
        Layout.preferredWidth: 1
        Layout.preferredHeight: 13
        color: Shell.theme.border
        Layout.alignment: Qt.AlignVCenter
    }

    component HeaderBadge: Rectangle {
        id: headerBadge
        property alias text: badgeLabel.text
        implicitWidth: badgeRow.implicitWidth + 16
        implicitHeight: 20
        radius: 10
        color: Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g, Shell.theme.accent.b, 0.10)
        border.width: 1
        border.color: Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g, Shell.theme.accent.b, 0.28)
        RowLayout {
            id: badgeRow
            anchors.centerIn: parent
            spacing: 4
            Rectangle { implicitWidth: 5; implicitHeight: 5; radius: 3; color: Shell.theme.accent }
            Text {
                id: badgeLabel
                color: Shell.theme.accentText
                font.pixelSize: 10
                font.weight: Font.DemiBold
            }
        }
    }

    StageBadge {
        visible: header.stageText !== ""
        text: header.stageText
        diameter: 32
        Layout.alignment: Qt.AlignTop
    }

    ColumnLayout {
        spacing: 2
        Layout.fillWidth: true
        Text {
            visible: header.kicker !== ""
            text: header.kicker
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
        // 标题与 badge 同一行
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            Text {
                visible: header.title !== ""
                text: header.title
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontTitle
                font.weight: Font.DemiBold
                elide: Text.ElideRight
                Layout.fillWidth: header.badgeText === ""
                Layout.minimumWidth: 0
            }
            HeaderBadge {
                visible: header.badgeText !== ""
                text: header.badgeText
                objectName: visible ? header.badgeObjectName : ""
            }
        }
        Text {
            visible: header.subtitle !== ""
            text: header.subtitle
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
    }

    Text {
        visible: header.status !== ""
        text: header.status
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        elide: Text.ElideRight
        Layout.maximumWidth: 240
        Layout.alignment: Qt.AlignVCenter
    }

    Text {
        visible: header.metaLabel !== ""
        text: header.metaLabel
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        elide: Text.ElideRight
        Layout.alignment: Qt.AlignVCenter
    }

    FxButton {
        objectName: header.secondaryObjectName
        visible: header.secondaryLabel !== ""
        label: header.secondaryLabel
        enabled: header.secondaryEnabled
        tier: "header"
        Layout.alignment: Qt.AlignVCenter
        onActivated: header.secondaryTriggered()
    }

    Text {
        visible: header.previewVisible
        text: header.previewLabel
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        Layout.alignment: Qt.AlignVCenter
    }

    // 失败态预览开关改用 OptionSwitcher：这是全站真实的二选一控件，
    // 让「选项动画」设置不再只作用于外观页的预览舞台（2026-11-04）。
    // currentIndex 绑外部状态、onActivated 回写外部状态（不自写 currentIndex，
    // 否则绑定被打断）；mode 直接读外观设置。
    OptionSwitcher {
        objectName: header.previewObjectName
        visible: header.previewVisible
        count: 2
        labels: [
            I18n.language !== "" ? I18n.text("flow.preview.off") : "",
            I18n.language !== "" ? I18n.text("flow.preview.on") : ""
        ]
        currentIndex: header.previewChecked ? 1 : 0
        mode: Shell.appearance.optionAnimation
        Layout.preferredWidth: 132
        Layout.alignment: Qt.AlignVCenter
        onActivated: function (index) { header.previewToggled(index === 1) }
    }

    PrimaryButton {
        objectName: header.primaryObjectName
        visible: header.primaryLabel !== ""
        label: header.primaryLabel
        enabled: header.primaryEnabled
        tier: "header"
        Layout.alignment: Qt.AlignVCenter
        onActivated: header.primaryTriggered()
    }
}
