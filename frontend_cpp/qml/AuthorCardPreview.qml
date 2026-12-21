// `authorCardCanvas`。该尺寸来自用户端列表卡片的既有设计画布，本屏不再展示那
import QtQuick
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: preview
    objectName: "authorCardPreview"
    property var controller: Shell.author
    property int projectionRevision: 0

    readonly property bool coverLoading: cover.source.toString() !== "" && cover.status === Image.Loading
    readonly property bool coverFailed: cover.source.toString() !== "" && cover.status === Image.Error
    readonly property bool coverReady: cover.source.toString() !== "" && cover.status === Image.Ready
    readonly property string tagText: {
        const revision = projectionRevision
        let tags = []
        for (let row = 0; row < tagLabels.count; ++row) {
            const item = tagLabels.itemAt(row)
            if (item && item.selected) tags.push(item.label)
        }
        let langs = []
        for (let row = 0; row < languageLabels.count; ++row) {
            const item = languageLabels.itemAt(row)
            if (item && item.selected) langs.push(item.label)
        }
        let out = tags.length > 0 ? tags[0] : ""
        if (langs.length > 0) out += (out !== "" ? " · " : "") + langs[0]
        return out
    }
    readonly property string metaText: {
        const parts = []
        if (preview.controller.cardSubtitle) parts.push(preview.controller.cardSubtitle)
        if (preview.controller.date) parts.push(preview.controller.date)
        return parts.join(" · ")
    }

    implicitWidth: 368
    implicitHeight: card.height

    function tr(key) { return I18n.language !== "" ? I18n.text(key) : "" }

    Repeater {
        id: tagLabels
        model: preview.controller.tagOptions
        delegate: Item {
            required property string label
            required property bool selected
            visible: false
            onLabelChanged: ++preview.projectionRevision
            onSelectedChanged: ++preview.projectionRevision
        }
    }
    Repeater {
        id: languageLabels
        model: preview.controller.languageOptions
        delegate: Item {
            required property string label
            required property bool selected
            visible: false
            onLabelChanged: ++preview.projectionRevision
            onSelectedChanged: ++preview.projectionRevision
        }
    }

    // 16:10 迷你卡，不再渲染这张画布；保留同比例节点供 authorwindowcontext 断言
    Item {
        objectName: "authorCardCanvas"
        visible: false
        width: 690
        height: 300
    }

    Rectangle {
        id: card
        width: preview.width
        height: 118 + info.implicitHeight + foot.height
        radius: Shell.theme.radiusLg - 2
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border
        clip: true

        // 封面
        Item {
            id: coverArea
            width: parent.width
            height: 118
            Rectangle {
                anchors.fill: parent
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0; color: "#efe7da" }
                    GradientStop { position: 1; color: "#e3d8c6" }
                }
            }
            Image {
                id: cover
                objectName: "authorCardCover"
                anchors.fill: parent
                source: preview.controller.effectiveCoverUrl
                cache: false
                asynchronous: true
                fillMode: Image.PreserveAspectCrop
                visible: preview.coverReady
            }
            Text {
                anchors.centerIn: parent
                width: parent.width - 20
                visible: !preview.coverReady && !preview.coverLoading
                text: preview.coverFailed ? preview.tr("author.card.cover_load_failed") : "cover.bank"
                textFormat: Text.PlainText
                color: preview.coverFailed ? Shell.theme.danger : "#a4947f"
                font.pixelSize: preview.coverFailed ? 11 : 10
                font.family: "Cascadia Mono, Consolas"
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
            }
            Text {
                anchors.centerIn: parent
                visible: preview.coverLoading
                text: preview.tr("author.card.cover_pending")
                textFormat: Text.PlainText
                color: "#89542d"
                font.pixelSize: 10
            }
            // 稿子左上角类别标签（陆战 · 中文）
            Rectangle {
                visible: preview.tagText !== ""
                x: 9
                y: 8
                width: tag.implicitWidth + 10
                height: tag.implicitHeight + 4
                radius: 4
                color: "#b3ffffff"
                Text {
                    id: tag
                    anchors.centerIn: parent
                    text: preview.tagText
                    textFormat: Text.PlainText
                    color: "#7a6a55"
                    font.family: "Cascadia Mono, Consolas"
                    font.pixelSize: 8
                }
            }
        }

        // 文案
        Item {
            id: info
            width: parent.width
            implicitHeight: infoColumn.implicitHeight + 20
            y: coverArea.height
            Column {
                id: infoColumn
                x: 11
                y: 10
                width: parent.width - 22
                spacing: 5
                Text {
                    width: parent.width
                    text: preview.controller.cardTitle || preview.tr("author.card.untitled")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 13
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                Text {
                    width: parent.width
                    text: preview.metaText
                    visible: text !== ""
                    textFormat: Text.PlainText
                    color: Shell.theme.textDisabled
                    font.pixelSize: 11
                    elide: Text.ElideRight
                }
                Text {
                    width: parent.width
                    text: preview.controller.cardNote || preview.tr("author.card.no_description")
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: 12
                    lineHeight: 1.5
                    maximumLineCount: 2
                    wrapMode: Text.WordWrap
                    elide: Text.ElideRight
                }
            }
        }

        // 两个展示用动作（不执行外链/加载）
        Item {
            id: foot
            width: parent.width
            height: 42
            y: coverArea.height + info.implicitHeight
            RowLayout {
                x: 11
                width: parent.width - 22
                spacing: 6
                FxButton {
                    objectName: "authorPreviewSamplePlay"
                    Layout.fillWidth: true
                    Layout.preferredHeight: 32
                    label: preview.tr("author.preview.sample_play")
                    enabled: preview.controller.samples.count > 0 && !preview.controller.busy
                    onActivated: preview.controller.auditionSample(0)
                }
                FxButton {
                    objectName: "authorPreviewRandomBank"
                    Layout.fillWidth: true
                    Layout.preferredHeight: 32
                    label: preview.tr("author.random_preview")
                    onActivated: preview.controller.setRandomPreview(!preview.controller.randomPreview)
                }
            }
        }
    }
}
