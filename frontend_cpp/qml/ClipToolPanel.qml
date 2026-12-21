// 视频裁剪面板：左素材 / 中预览 / 右导出。
//
// 左：素材库卡（搜索 / 列表 / 说话人目录）；中：预览 + 时间轴 + 分段卡；
// 右：导出卡（导出到 / 格式 / 命名 / 前缀 / 逐文件名结果）。
// 播放器是自绘的 VideoPreviewItem（QMediaPlayer+QVideoSink，禁止 QVideoWidget 与
// 独立窗口，也不依赖 QML 的 QtMultimedia 插件）；
// 播放头经 `setPlayhead` 回写，时间轴编辑全在服务侧 ClipTimelineModel。
// 页头（返回首页 / 导入视频 / 更改素材库位置 / 刷新）在 PageVoiceTools。
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import Vocalis 1.0

Item {
    id: panel

    // Hidden, kept-alive tools must not consume project keyboard shortcuts.
    onVisibleChanged: { if (!visible) video.pause() }

    function text(key) {
        return I18n.language !== "" ? I18n.text(key) : ""
    }

    // 3c：「将使用：×××」——把当前分离后端与权重文件名说清楚，别只写「去背景音乐」。
    // 短名键（2026-12-09）：uses 行只有 ~364px（fillWidth 余 button），带括号说明的
    // 全名三语都放不下且省略号切掉的是权重文件名；短名 + 权重文件名才量得下。
    readonly property var separationBackendLabels: ({
        mini_onnx: "tools.clip.separation.name_mini",
        bs_roformer: "tools.clip.separation.name_revive",
        mel_band: "tools.clip.separation.name_mel"
    })
    function separationModelName() {
        const path = Shell.clip.separationModel
        if (!path) return "—"
        const parts = String(path).split(/[\\/]/)
        return parts[parts.length - 1]
    }
    function separationUsesLabel() {
        const key = separationBackendLabels[Shell.clip.separationBackend]
                     || "settings.separation.backend_mini"
        return text("tools.clip.separation.uses")
                .replace("{backend}", text(key))
                .replace("{model}", separationModelName())
    }

    // 快捷键让键判据（实测 Qt 6.7.3 + Controls.Basic）：`activeFocusItem` 就是
    // FxTextField 本身（不是内部编辑器），所以 instanceof TextField 命中我们自己
    // 的输入控件；普通可聚焦 Item 为 false。`is` 运算符在本机 qml runtime 里
    // 解析不过，只能用了 instanceof。
    readonly property var focusedItem: panel.Window.window
                                        ? panel.Window.window.activeFocusItem : null
    readonly property bool typingText: focusedItem !== null
                                       && focusedItem !== undefined
                                       && focusedItem instanceof TextField

    // 修边拖拽的本地视觉覆盖：服务端 begin 手势的回执带回旧段表，
    // 若直接绑服务端值，段块会在拖拽途中被弹回去一次。
    property var trimDrag: null

    // 提交元数据放在根 Item：手柄 MouseArea 会被 beginGesture 回执触发的
    // applyTimeline 重建（实测拖拽途中 Component.onDestruction 触发），
    // onReleased / onCanceled 都收不到，trimDrag 会烂在根上、段表不更新。
    // 根 Item 上的元数据不随 delegate 销毁，由兜底 Timer 完成提交。
    property var trimMeta: null
    property real trimLastMoveMs: 0

    function commitTrimGuard() {
        if (trimDrag === null || trimMeta === null) return
        const meta = trimMeta
        trimMeta = null
        finishTrim(meta.index, meta.side, meta.originStart, meta.originEnd)
    }

    function finishTrim(index, side, originStart, originEnd) {
        if (trimDrag === null) return
        const drag = trimDrag
        trimDrag = null
        trimMeta = null
        if (drag.startMs === originStart && drag.endMs === originEnd) {
            Shell.clip.abortGesture()   // 只按了一下没动：不留空的撤销步
            return
        }
        const boundary = side === "left" ? drag.startMs : drag.endMs
        Shell.clip.seekPlayhead(boundary)
        if (side === "left") Shell.clip.trimLeftAt(index, boundary)
        else Shell.clip.trimRightAt(index, boundary)
        Shell.clip.endGesture()
    }

    function cancelTrim() {
        if (trimDrag === null) return
        trimDrag = null
        trimMeta = null
        Shell.clip.abortGesture()
    }

    // 播放头 / 总时长显示（mm:ss.cc；纯排版格式化，不参与业务判断）
    function timecode(ms) {
        const total = Math.max(0, ms)
        const minutes = Math.floor(total / 60000)
        const seconds = Math.floor((total % 60000) / 1000)
        const centis = Math.floor((total % 1000) / 10)
        const pad = function (value) { return value < 10 ? "0" + value : "" + value }
        return pad(minutes) + ":" + pad(seconds) + "." + pad(centis)
    }

    Connections {
        target: Shell.clip
        function onGestureCancelled() { panel.trimDrag = null; panel.trimMeta = null }
    }

    // 拖拽停止 300ms 后仍未收到 onReleased 就按最后一次 trimDrag 提交：
    // 覆盖 delegate 在手势中途被重建的情况；正常 release 会先提交，
    // 此时 trimDrag 已为 null，Timer 自动停且不会重复提交。
    Timer {
        interval: 120
        repeat: true
        running: panel.trimDrag !== null
        onTriggered: {
            if (panel.trimDrag === null) return
            if (Date.now() - panel.trimLastMoveMs < 300) return
            panel.commitTrimGuard()
        }
    }

    FolderDialog {
        id: exportDirDialog
        title: panel.text("tools.clip.pick_export_dir")
        onAccepted: Shell.clip.setExportFolder(selectedFolder)
    }

    component Note: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        wrapMode: Text.Wrap
    }
    // 卡内字段小标签（.kv 左侧）
    component FieldLabel: Text {
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: 10
    }
    // 说话人目录动作按钮
    component DirButton: Rectangle {
        id: dirButton
        property string label: ""
        signal activated()
        implicitHeight: 26
        height: 26
        radius: 7
        color: dirButton.enabled
               ? (dirButtonHover.hovered ? Shell.theme.tint : Shell.theme.surface)
               : Shell.theme.surfaceAlt
        border.width: 1
        border.color: dirButton.activeFocus ? Shell.theme.focusRing
                    : dirButton.enabled ? Shell.theme.borderStrong : Shell.theme.border
        opacity: dirButton.enabled ? 1 : 0.55
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: dirButton.label
        Text {
            id: dirButtonText
            anchors.fill: parent
            anchors.leftMargin: 8
            anchors.rightMargin: 8
            text: dirButton.label
            textFormat: Text.PlainText
            color: Shell.theme.text
            font.pixelSize: 11
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
            wrapMode: Text.NoWrap
            ToolTip.visible: truncated && dirButtonHover.hovered
            ToolTip.text: dirButton.label
            ToolTip.delay: 500
        }
        HoverHandler { id: dirButtonHover }
        MouseArea {
            anchors.fill: parent
            enabled: dirButton.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: {
                dirButton.forceActiveFocus()
                dirButton.activated()
            }
        }
        Keys.onReturnPressed: dirButton.activated()
        Keys.onSpacePressed: dirButton.activated()
    }

    RowLayout {
        id: body
        anchors.fill: parent
        spacing: 12

        // 左：素材库
        FxCard {
            id: libraryCard
            objectName: "clipLibraryCard"
            Layout.preferredWidth: 262
            Layout.minimumWidth: 262
            Layout.maximumWidth: 262
            Layout.fillHeight: true
            bodyFill: true
            clip: true
            title: panel.text("tools.clip.root")
            meta: Shell.clip.summary
            headerAction: Component {
                FxButton {
                    objectName: "clipDownloadVideo"
                    compact: true
                    label: panel.text("tools.clip.download_video")
                    onActivated: Shell.videoDownload.open()
                }
            }

            // 搜索
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 42
                FxTextField {
                    id: assetSearch
                    objectName: "clipAssetSearch"
                    anchors.fill: parent
                    anchors.margins: 8
                    placeholderText: panel.text("tools.clip.search")
                    onTextEdited: Shell.clip.assetFilter = text
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    height: 1
                    color: Shell.theme.border
                }
            }

            Text {
                Layout.fillWidth: true
                Layout.topMargin: 6
                visible: Shell.clip.truncated
                text: panel.text("tools.clip.truncated")
                color: Shell.theme.warning
                font.pixelSize: Shell.theme.fontMicro
                wrapMode: Text.WordWrap
            }
            Text {
                Layout.fillWidth: true
                visible: Shell.clip.errorLabel !== ""
                text: Shell.clip.errorLabel
                color: Shell.theme.failure
                font.pixelSize: Shell.theme.fontMicro
                wrapMode: Text.WordWrap
            }

            // 素材列表
            ListView {
                id: assetList
                objectName: "clipAssetList"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: 1
                model: Shell.clip.assets
                ScrollBar.vertical: VScrollBar { compact: true; hoverEnabled: true; policy: ScrollBar.AsNeeded }
                delegate: Rectangle {
                    required property int index
                    required property string nameLabel
                    required property string folderLabel
                    required property string sizeLabel
                    width: assetList.width
                    height: 46
                    color: Shell.clip.currentRow === index ? Shell.theme.tint : "transparent"
                    // 选中态左侧 2px 强调条（稿子 .asset.on 的 inset 阴影等价物）
                    Rectangle {
                        width: 2
                        height: parent.height
                        color: Shell.theme.accent
                        visible: Shell.clip.currentRow === index
                    }
                    // 先建 MouseArea（下层），按钮在后（上层），这样「从列表移除」不会被整行点击吞掉
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: Shell.clip.selectAsset(index)
                    }
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 8
                        spacing: 9
                        Rectangle {
                            Layout.preferredWidth: 44
                            Layout.preferredHeight: 30
                            radius: 5
                            color: Shell.theme.surfaceAlt
                            border.width: 1
                            border.color: Shell.theme.border
                            Image {
                                objectName: "clipAssetThumb"
                                anchors.fill: parent
                                anchors.margins: 1
                                visible: Shell.clip.currentRow === index
                                         && Shell.clip.thumbPath !== ""
                                source: visible ? Shell.clip.thumbPath : ""
                                fillMode: Image.PreserveAspectCrop
                                asynchronous: true
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 1
                            Text {
                                Layout.fillWidth: true
                                text: nameLabel
                                textFormat: Text.PlainText
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontCaption
                                elide: Text.ElideRight
                            }
                            Text {
                                Layout.fillWidth: true
                                text: folderLabel + " · " + sizeLabel
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: 9
                                elide: Text.ElideRight
                            }
                        }
                        FxButton {
                            objectName: "clipAssetRemove"
                            label: panel.text("tools.clip.remove_from_list")
                            compact: true
                            onActivated: Shell.clip.removeAsset(index)
                        }
                    }
                }
                Text {
                    anchors.centerIn: parent
                    width: Math.max(0, parent.width - 24)
                    visible: Shell.clip.assets.count === 0
                    text: panel.text("tools.clip.empty")
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontCaption
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }
            }

            // 说话人目录
            Rectangle {
                Layout.fillWidth: true
                Layout.leftMargin: -2
                Layout.rightMargin: -2
                implicitHeight: speakerColumn.implicitHeight
                color: "transparent"
                ColumnLayout {
                    id: speakerColumn
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    spacing: 8
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 1
                        color: Shell.theme.border
                    }
                    FieldLabel { text: panel.text("tools.clip.speaker_name") }
                    FxTextField {
                        id: speakerField
                        objectName: "clipSpeakerName"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 30
                        placeholderText: panel.text("tools.clip.speaker_name")
                    }
                    // 2×2 等宽网格：每行两个，宽 =（区宽 − 列间距）/ 2
                    Grid {
                        id: folderGrid
                        Layout.fillWidth: true
                        columns: 2
                        columnSpacing: 6
                        rowSpacing: 6
                        readonly property real cellWidth: Math.max(0, (width - columnSpacing) / 2)
                        DirButton {
                            objectName: "clipFolderAdd"
                            width: folderGrid.cellWidth
                            label: panel.text("tools.clip.speaker_new")
                            enabled: speakerField.text.trim().length > 0
                            onActivated: {
                                Shell.clip.addSpeakerFolder(speakerField.text)
                                speakerField.text = ""
                            }
                        }
                        DirButton {
                            objectName: "clipFolderEnsure"
                            width: folderGrid.cellWidth
                            label: panel.text("tools.clip.speaker_ensure")
                            onActivated: Shell.clip.ensureSpeakerFolders()
                        }
                        DirButton {
                            objectName: "clipFolderRename"
                            width: folderGrid.cellWidth
                            label: panel.text("tools.clip.speaker_rename")
                            enabled: Shell.clip.currentFolderPath !== "" && !Shell.clip.envOverride
                            onActivated: Shell.clip.renameSpeakerFolder(Shell.clip.currentFolderPath,
                                                                        speakerField.text)
                        }
                        DirButton {
                            objectName: "clipFolderRemove"
                            width: folderGrid.cellWidth
                            label: panel.text("tools.clip.speaker_remove")
                            enabled: Shell.clip.currentFolderPath !== ""
                            onActivated: Shell.clip.removeSpeakerFolder(Shell.clip.currentFolderPath)
                        }
                    }
                    // 根目录行：路径占剩余宽（mono 11 中省略）+ 固定宽 84 的恢复按钮
                    Row {
                        id: rootRow
                        Layout.fillWidth: true
                        Layout.preferredHeight: 26
                        spacing: 6
                        Text {
                            id: rootPathLabel
                            width: Math.max(0, rootRow.width - resetRootButton.width - rootRow.spacing)
                            height: rootRow.height
                            text: Shell.clip.libraryRoot
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: 11
                            font.family: "Consolas"
                            elide: Text.ElideMiddle
                            wrapMode: Text.NoWrap
                            verticalAlignment: Text.AlignVCenter
                            ToolTip.visible: truncated && rootPathHover.hovered
                            ToolTip.text: Shell.clip.libraryRoot
                            ToolTip.delay: 500
                            HoverHandler { id: rootPathHover }
                        }
                        DirButton {
                            id: resetRootButton
                            objectName: "clipResetRoot"
                            width: 84
                            label: panel.text("tools.clip.reset_root")
                            enabled: !Shell.clip.envOverride
                            onActivated: Shell.clip.resetRoot()
                        }
                    }
                }
            }
        }

        // 中：预览 + 分段
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 12

            // 预览卡
            FxCard {
                id: previewCard
                objectName: "clipPreviewCard"
                Layout.fillWidth: true
                Layout.preferredHeight: 408
                Layout.minimumHeight: 250
                bodyFill: true
                clip: true
                title: Shell.clip.currentName !== "" ? Shell.clip.currentName
                                                     : panel.text("tools.clip.pick_asset")
                meta: Shell.clip.durationMs > 0
                      ? panel.timecode(Shell.clip.playheadMs) + " / " + panel.timecode(Shell.clip.durationMs)
                      : ""

                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: 0

                    // 画面舞台（稿子 .stage：整块深色底 + 居中严格 16:9 画框，无黑边）
                    Item {
                        id: previewHost
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: 160
                        Rectangle {
                            anchors.fill: parent
                            color: "#20201d"
                            radius: Shell.theme.radiusSm
                        }
                        Rectangle {
                            id: previewFrame
                            anchors.centerIn: parent
                            readonly property real boxWidth:
                                Math.min(previewHost.width, previewHost.height * 16 / 9)
                            width: boxWidth
                            height: boxWidth * 9 / 16
                            color: "#20201d"
                            radius: Shell.theme.radiusSm
                            clip: true
                            VideoPreviewItem {
                                id: video
                                objectName: "clipPreview"
                                anchors.fill: parent
                                source: Shell.clip.currentPath
                                onPositionChanged: Shell.clip.setPlayhead(positionMs)
                            }
                            // 时间轴跳转驱动播放器：seekRequested 之前没有消费者
                            Connections {
                                target: Shell.clip
                                function onSeekRequested(ms) {
                                    if (video.positionMs !== ms) video.seekTo(ms);
                                }
                            }
                            Text {
                                anchors.centerIn: parent
                                visible: Shell.clip.currentName === ""
                                text: panel.text("tools.clip.pick_asset")
                                textFormat: Text.PlainText
                                color: "white"
                                opacity: 0.7
                                font.pixelSize: Shell.theme.fontCaption
                            }
                            Text {
                                anchors.right: parent.right
                                anchors.bottom: parent.bottom
                                anchors.margins: 8
                                visible: Shell.clip.durationMs > 0
                                text: panel.timecode(Shell.clip.playheadMs) + " / "
                                      + panel.timecode(Shell.clip.durationMs)
                                textFormat: Text.PlainText
                                color: "#cfc6ba"
                                font.pixelSize: 11
                                font.family: "Consolas"
                            }
                        }
                    }

                    // 时间轴视口（任务 D · M4）：滚轮以鼠标为锚点缩放、中键拖拽平移、拖动播放头时擦出胶片带对应的那一格
                    Item {
                        id: timeline
                        objectName: "clipTimeline"
                        Layout.fillWidth: true
                        Layout.preferredHeight: 44
                        visible: Shell.clip.durationMs > 0

                        readonly property var view: Shell.clip.timeline

                        Binding {
                            target: timeline.view
                            property: "durationMs"
                            value: Shell.clip.durationMs
                            restoreMode: Binding.RestoreNone
                        }
                        Binding {
                            target: timeline.view
                            property: "viewportWidth"
                            value: timeline.width
                            restoreMode: Binding.RestoreNone
                        }

                        Rectangle {
                            anchors.fill: parent
                            radius: Shell.theme.radiusSm
                            color: Shell.theme.surfaceAlt
                        }

                        Item {
                            id: timelineTrack
                            objectName: "clipTimelineTrack"
                            anchors.fill: parent
                            clip: true

                            // 空白处：中键拖拽平移、Shift+滚轮横移、滚轮缩放、单击定位
                            MouseArea {
                                id: timelineMouse
                                objectName: "clipTimelineBackground"
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                acceptedButtons: Qt.LeftButton | Qt.MiddleButton
                                property bool panning: false
                                property bool scrubbing: false
                                property bool marquee: false
                                property bool moved: false
                                property real lastX: 0
                                property real pressX: 0
                                property real currentX: 0

                                onPressed: function (mouse) {
                                    timelineMouse.lastX = mouse.x
                                    timelineMouse.pressX = mouse.x
                                    timelineMouse.currentX = mouse.x
                                    timelineMouse.moved = false
                                    if (mouse.button === Qt.MiddleButton) {
                                        timelineMouse.panning = true
                                        return
                                    }
                                    // 播放头附近 6px 内按下＝拖动擦洗；其余＝框选候选
                                    const playheadX = timeline.view.padding
                                            + Shell.clip.playheadMs * timeline.view.pxPerMs
                                            - timeline.view.contentX
                                    if (Math.abs(mouse.x - playheadX) <= 6) {
                                        timelineMouse.scrubbing = true
                                        Shell.clip.seekPlayhead(timeline.view.msAt(mouse.x))
                                    } else {
                                        timelineMouse.marquee = true
                                    }
                                }
                                onPositionChanged: function (mouse) {
                                    timelineMouse.currentX = mouse.x
                                    if (timelineMouse.panning) {
                                        timeline.view.panBy(timelineMouse.lastX - mouse.x)
                                        timelineMouse.lastX = mouse.x
                                        return
                                    }
                                    if (timelineMouse.scrubbing) {
                                        if (Math.abs(mouse.x - timelineMouse.pressX) > 3) {
                                            timelineMouse.moved = true
                                        }
                                        Shell.clip.seekPlayhead(timeline.view.msAt(mouse.x))
                                        return
                                    }
                                    if (timelineMouse.marquee
                                            && Math.abs(mouse.x - timelineMouse.pressX) > 3) {
                                        timelineMouse.moved = true
                                    }
                                }
                                onReleased: {
                                    if (timelineMouse.scrubbing) {
                                        // 擦洗完把模型播放头同步到最后位置：服务端是权威，缺这一步，select 的回执会带着旧播放头把界面拽回起点
                                        Shell.clip.selectAt(timeline.view.msAt(
                                                                timelineMouse.currentX))
                                    } else if (timelineMouse.moved && timelineMouse.marquee) {
                                        const from = timeline.view.msAt(timelineMouse.pressX)
                                        const to = timeline.view.msAt(timelineMouse.currentX)
                                        const low = Math.min(from, to)
                                        const high = Math.max(from, to)
                                        // 与旧页面同口径：不足 100ms 的框选当误触，不建段
                                        if (high - low >= 100) Shell.clip.addSegment(low, high)
                                        else Shell.clip.seekPlayhead(to)
                                    } else if (!timelineMouse.moved && !timelineMouse.panning) {
                                        Shell.clip.selectAt(timeline.view.msAt(timelineMouse.pressX))
                                    }
                                    timelineMouse.panning = false
                                    timelineMouse.scrubbing = false
                                    timelineMouse.marquee = false
                                    timelineMouse.moved = false
                                }
                                onCanceled: {
                                    timelineMouse.panning = false
                                    timelineMouse.scrubbing = false
                                    timelineMouse.marquee = false
                                    timelineMouse.moved = false
                                }
                                onWheel: function (wheel) {
                                    if (wheel.modifiers & Qt.ShiftModifier) {
                                        const dx = wheel.angleDelta.x !== 0 ? wheel.angleDelta.x
                                                                             : wheel.angleDelta.y
                                        if (dx !== 0) {
                                            timeline.view.panBy(-dx)
                                            wheel.accepted = true
                                        }
                                        return
                                    }
                                    if (wheel.angleDelta.y !== 0) {
                                        timeline.view.zoomAt(wheel.x, wheel.angleDelta.y > 0
                                                                    ? timeline.view.zoomStep
                                                                    : 1.0 / timeline.view.zoomStep)
                                        wheel.accepted = true
                                    }
                                }
                            }

                            Repeater {
                                model: Shell.clip.segments
                                Rectangle {
                                    id: segmentBlock
                                    required property int index
                                    required property int startMs
                                    required property int endMs
                                    required property bool exportEnabled
                                    // 修边拖拽期间用本地视觉值：begin/end 手势的回执会带回
                                    readonly property bool trimming: panel.trimDrag !== null
                                            && panel.trimDrag.index === index
                                    readonly property int shownStart: trimming
                                            ? panel.trimDrag.startMs : startMs
                                    readonly property int shownEnd: trimming
                                            ? panel.trimDrag.endMs : endMs
                                    x: timeline.view.padding
                                       + shownStart * timeline.view.pxPerMs - timeline.view.contentX
                                    width: Math.max(2, (shownEnd - shownStart)
                                                       * timeline.view.pxPerMs)
                                    height: timelineTrack.height - 16
                                    anchors.verticalCenter: parent.verticalCenter
                                    radius: 3
                                    color: !exportEnabled
                                           ? Shell.theme.surface
                                           : (Shell.clip.selected === index
                                              ? Shell.theme.accent : Shell.theme.tint)
                                    border.width: 1
                                    border.color: Shell.theme.border

                                    // 6px 命中区必须看得见，否则没人知道能在这里拖
                                    Rectangle {
                                        objectName: "clipTrimHandleLeft" + segmentBlock.index
                                        anchors.left: parent.left
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: 6
                                        height: parent.height
                                        visible: parent.width > 12
                                        color: Shell.theme.surface
                                        opacity: 0.55
                                        radius: 2

                                        MouseArea {
                                        id: leftHandleHover
                                        anchors.fill: parent
                                        property real pressTrackX: 0
                                        property int originStart: 0
                                        property int originEnd: 0

                                        onPressed: function (mouse) {
                                            pressTrackX = mapToItem(timelineTrack, mouse.x,
                                                                    mouse.y).x
                                            originStart = segmentBlock.startMs
                                            originEnd = segmentBlock.endMs
                                            panel.trimDrag = { index: segmentBlock.index,
                                                               startMs: originStart,
                                                               endMs: originEnd }
                                            panel.trimMeta = { index: segmentBlock.index,
                                                               side: "left",
                                                               originStart: originStart,
                                                               originEnd: originEnd }
                                            panel.trimLastMoveMs = Date.now()
                                            Shell.clip.beginGesture("trimLeft")
                                        }
                                        onPositionChanged: function (mouse) {
                                            if (!pressed || panel.trimDrag === null) return
                                            const delta = (mapToItem(timelineTrack, mouse.x,
                                                                     mouse.y).x - pressTrackX)
                                                          / timeline.view.pxPerMs
                                            const next = Math.max(0, Math.min(originEnd - 50,
                                                                              Math.round(
                                                                                  originStart + delta)))
                                            panel.trimDrag = { index: segmentBlock.index,
                                                               startMs: next,
                                                               endMs: originEnd }
                                            panel.trimLastMoveMs = Date.now()
                                        }
                                        onReleased: panel.finishTrim(segmentBlock.index, "left", originStart, originEnd)
                                        onCanceled: panel.cancelTrim()
                                        }
                                    }

                                    Rectangle {
                                        objectName: "clipTrimHandleRight" + segmentBlock.index
                                        anchors.right: parent.right
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: 6
                                        height: parent.height
                                        visible: parent.width > 12
                                        color: rightHandleHover.containsMouse
                                               ? Shell.theme.accent : Shell.theme.surface
                                        opacity: rightHandleHover.containsMouse ? 0.9 : 0.55
                                        radius: 2

                                        MouseArea {
                                        id: rightHandleHover
                                        anchors.fill: parent
                                        property real pressTrackX: 0
                                        property int originStart: 0
                                        property int originEnd: 0

                                        onPressed: function (mouse) {
                                            pressTrackX = mapToItem(timelineTrack, mouse.x,
                                                                    mouse.y).x
                                            originStart = segmentBlock.startMs
                                            originEnd = segmentBlock.endMs
                                            panel.trimDrag = { index: segmentBlock.index,
                                                               startMs: originStart,
                                                               endMs: originEnd }
                                            panel.trimMeta = { index: segmentBlock.index,
                                                               side: "right",
                                                               originStart: originStart,
                                                               originEnd: originEnd }
                                            panel.trimLastMoveMs = Date.now()
                                            Shell.clip.beginGesture("trimRight")
                                        }
                                        onPositionChanged: function (mouse) {
                                            if (!pressed || panel.trimDrag === null) return
                                            const delta = (mapToItem(timelineTrack, mouse.x,
                                                                     mouse.y).x - pressTrackX)
                                                          / timeline.view.pxPerMs
                                            const next = Math.min(Shell.clip.durationMs,
                                                                  Math.max(originStart + 50,
                                                                           Math.round(
                                                                               originEnd + delta)))
                                            panel.trimDrag = { index: segmentBlock.index,
                                                               startMs: originStart,
                                                               endMs: next }
                                            panel.trimLastMoveMs = Date.now()
                                        }
                                        onReleased: panel.finishTrim(segmentBlock.index, "right", originStart, originEnd)
                                        onCanceled: panel.cancelTrim()
                                        }
                                    }
                                }
                            }

                            // 框选矩形（只在时间轴内滚动，跟着 contentX 走）
                            Rectangle {
                                objectName: "clipTimelineMarqueeRect"
                                visible: timelineMouse.moved && timelineMouse.marquee
                                x: Math.min(timelineMouse.pressX, timelineMouse.currentX)
                                width: Math.abs(timelineMouse.currentX - timelineMouse.pressX)
                                y: 0
                                height: timelineTrack.height
                                color: Shell.theme.tint
                                opacity: 0.45
                                border.width: 1
                                border.color: Shell.theme.accent
                            }

                            Rectangle {
                                objectName: "clipTimelinePlayhead"
                                // 只有光标读逐帧推算位置（平滑）；剪切/分段/导出/发给服务端的
                                // 仍是 Shell.clip.playheadMs。暂停与拖动擦洗时直接跟真实播放头：
                                // 那两种情况下「立刻跟手」比「平滑」重要，也不等播放器 seek 回执。
                                readonly property int cursorMs:
                                    (video.playing && !timelineMouse.scrubbing)
                                    ? video.smoothPositionMs : Shell.clip.playheadMs
                                x: timeline.view.padding
                                   + cursorMs * timeline.view.pxPerMs
                                   - timeline.view.contentX - 1
                                width: 2
                                height: timelineTrack.height
                                color: Shell.theme.failure
                            }
                        }

                        // 擦洗预览：只显示胶片带里播放头所在的那一格
                        Image {
                            id: scrubPreview
                            objectName: "clipTimelineScrub"
                            readonly property real cellWidth: Shell.clip.stripFrames > 0
                                    ? sourceSize.width / Shell.clip.stripFrames : 0
                            width: 96
                            height: 54
                            visible: timelineMouse.scrubbing && Shell.clip.stripFrames > 0
                                     && Shell.clip.stripPath !== "" && sourceSize.width > 0
                            source: Shell.clip.stripPath !== ""
                                    ? Shell.urlForPath(Shell.clip.stripPath) : ""
                            fillMode: Image.PreserveAspectCrop
                            asynchronous: true
                            clip: true
                            sourceClipRect: visible
                                            ? Qt.rect(Shell.clip.stripFrameIndex(Shell.clip.playheadMs)
                                                      * cellWidth, 0, cellWidth, sourceSize.height)
                                            : Qt.rect(0, 0, -1, -1)
                            x: Math.max(timeline.view.padding,
                                        Math.min(timeline.width - width - timeline.view.padding,
                                                 timeline.view.padding
                                                 + Shell.clip.playheadMs * timeline.view.pxPerMs
                                                 - timeline.view.contentX - width / 2))
                            y: -height - 2
                            z: 2
                        }
                    }

                    // 传输条（.transport）：播放 / 静音检测 / 应用 / 清除 / 适应窗口 + 时间
                    Item {
                        Layout.fillWidth: true
                        implicitHeight: 44
                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            spacing: 8
                            FxButton {
                                objectName: "clipPlay"
                                label: video.playing
                                       ? panel.text("tools.manual.pause")
                                       : panel.text("tools.manual.play")
                                enabled: Shell.clip.currentName !== ""
                                onActivated: video.toggle()
                            }
                            FxButton {
                                label: panel.text("tools.clip.detect")
                                // 预处理期间也允许点击：请求会排队，等当前作业结束后自动执行，
                                // 不再静默丢失或弹「已有作业在跑」。
                                enabled: Shell.clip.currentName !== ""
                                onActivated: Shell.clip.detectSilence()
                            }
                            FxButton {
                                label: panel.text("tools.clip.apply_proposals")
                                enabled: Shell.clip.silenceProposals.length > 0
                                onActivated: Shell.clip.applySilenceProposals()
                            }
                            FxButton {
                                objectName: "clipSilenceClear"
                                label: panel.text("tools.clip.silence_clear")
                                compact: true
                                // clearSilenceProposals 一直在控制器里，之前没有入口
                                enabled: Shell.clip.silenceProposals.length > 0
                                onActivated: Shell.clip.clearSilenceProposals()
                            }
                            FxButton {
                                objectName: "clipTimelineZoomFit"
                                label: panel.text("tools.clip.zoom_fit")
                                compact: true
                                onActivated: Shell.clip.timeline.fitToWidth()
                            }
                            Item { Layout.fillWidth: true }
                            Text {
                                text: Shell.clip.playheadMs + " / " + Shell.clip.durationMs + " ms"
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: 11
                                font.family: "Consolas"
                            }
                        }
                        Rectangle {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            height: 1
                            color: Shell.theme.border
                        }
                    }

                    // 静音候选逐条勾选：只有勾上的会进「应用建议分段」
                    ListView {
                        objectName: "clipSilenceProposalList"
                        visible: Shell.clip.silenceProposals.length > 0
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(3, Shell.clip.silenceProposals.length)
                                                * 26
                        clip: true
                        spacing: 1
                        model: Shell.clip.silenceProposals
                        delegate: RowLayout {
                            required property int index
                            required property var modelData
                            width: ListView.view.width
                            spacing: Shell.theme.spaceSm
                            FxSwitch {
                                objectName: "clipSilenceProposal" + index
                                checked: modelData.checked
                                accessibleName: panel.text("tools.clip.apply_proposals")
                                onToggled: function (on) { Shell.clip.toggleProposal(index) }
                            }
                            Text {
                                Layout.fillWidth: true
                                text: modelData.label
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                elide: Text.ElideRight
                            }
                        }
                    }
                }
            }

            // 分段卡
            FxCard {
                id: segmentsCard
                objectName: "clipSegmentsCard"
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 180
                bodyFill: true
                title: panel.text("tools.clip.segments")
                meta: Shell.clip.previewNames.length > 0 ? String(Shell.clip.previewNames.length) : ""

                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: 0

                    ListView {
                        id: scriptList
                        objectName: "clipScriptList"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        spacing: 1
                        model: Shell.clip.segments
                        ScrollBar.vertical: VScrollBar { compact: true; hoverEnabled: true; policy: ScrollBar.AsNeeded }
                        delegate: Rectangle {
                            id: segmentRow
                            required property int index
                            required property string rangeLabel
                            required property string segmentText
                            required property bool exportEnabled
                            width: scriptList.width
                            height: 38
                            color: Shell.clip.selected === index ? Shell.theme.tint
                                 : (rowHover.hovered ? Shell.theme.hover : "transparent")
                            Rectangle {
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.bottom: parent.bottom
                                height: 1
                                color: Shell.theme.border
                            }
                            MouseArea {
                                anchors.fill: parent
                                onClicked: Shell.clip.selectSegment(index)
                            }
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 10
                                anchors.rightMargin: 10
                                spacing: 9
                                Text {
                                    Layout.preferredWidth: 96
                                    text: segmentRow.rangeLabel
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: 11
                                    font.family: "Consolas"
                                    elide: Text.ElideRight
                                }
                                FxTextField {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 26
                                    text: segmentRow.segmentText
                                    placeholderText: panel.text("tools.clip.text_placeholder")
                                    onEditingFinished: Shell.clip.setSegmentText(segmentRow.index, text)
                                }
                                FxSwitch {
                                    checked: segmentRow.exportEnabled
                                    accessibleName: panel.text("tools.clip.export_column")
                                    onToggled: function (on) { Shell.clip.setSegmentExport(segmentRow.index, on) }
                                }
                            }
                            HoverHandler { id: rowHover }
                        }
                        Text {
                            anchors.centerIn: parent
                            width: Math.max(0, parent.width - 32)
                            visible: Shell.clip.segments.count === 0
                            text: panel.text("tools.clip.script_hint")
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontMicro
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.Wrap
                        }
                    }

                    // 分段动作条（.segs footer）：左裁剪 / 右裁剪 / 中点分割 / 删除此段 + 撤销 / 重做
                    Item {
                        Layout.fillWidth: true
                        implicitHeight: 46
                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            spacing: 6
                            FxButton {
                                label: panel.text("tools.clip.trim_left")
                                enabled: Shell.clip.selected >= 0
                                onActivated: Shell.clip.trimLeft()
                            }
                            FxButton {
                                label: panel.text("tools.clip.trim_right")
                                enabled: Shell.clip.selected >= 0
                                onActivated: Shell.clip.trimRight()
                            }
                            FxButton {
                                label: panel.text("tools.clip.split")
                                enabled: Shell.clip.selected >= 0
                                onActivated: Shell.clip.splitAt()
                            }
                            FxButton {
                                label: panel.text("tools.clip.delete")
                                enabled: Shell.clip.selected >= 0
                                onActivated: Shell.clip.deleteSelected()
                            }
                            Item { Layout.fillWidth: true }
                            Image {
                                visible: Shell.clip.stripPath !== ""
                                Layout.preferredHeight: 28
                                Layout.preferredWidth: 180
                                fillMode: Image.PreserveAspectCrop
                                asynchronous: true
                                source: Shell.clip.stripPath !== ""
                                        ? Shell.urlForPath(Shell.clip.stripPath) : ""
                                clip: true
                            }
                            FxButton {
                                label: panel.text("tools.clip.undo")
                                enabled: Shell.clip.canUndo
                                onActivated: Shell.clip.undo()
                            }
                            FxButton {
                                label: panel.text("tools.clip.redo")
                                enabled: Shell.clip.canRedo
                                onActivated: Shell.clip.redo()
                            }
                        }
                        Rectangle {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: parent.top
                            height: 1
                            color: Shell.theme.border
                        }
                    }
                }
            }
        }

        // 右：导出
        FxCard {
            id: exportCard
            objectName: "clipExportCard"
            Layout.preferredWidth: 296
            Layout.minimumWidth: 296
            Layout.maximumWidth: 296
            Layout.fillHeight: true
            bodyFill: true
            title: panel.text("tools.clip.export")
            meta: Shell.clip.previewNames.length > 0 ? String(Shell.clip.previewNames.length) : ""

            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 0
                ScrollView {
                    id: exportScroll
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    contentWidth: availableWidth
                    ScrollBar.vertical: VScrollBar { compact: true; hoverEnabled: true; policy: ScrollBar.AsNeeded }
                    ColumnLayout {
                        width: exportScroll.availableWidth
                        spacing: 10
                        // 导出到
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            FieldLabel { text: panel.text("tools.clip.export_to") }
                            Item { Layout.fillWidth: true }
                        }
                        Text {
                            Layout.fillWidth: true
                            text: Shell.clip.exportFolder
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: 11
                            font.family: "Consolas"
                            elide: Text.ElideMiddle
                        }
                        FxButton {
                            Layout.fillWidth: true
                            compact: true
                            label: panel.text("tools.clip.pick_export_dir")
                            onActivated: exportDirDialog.open()
                        }
                        // 格式
                        FieldLabel {
                            text: panel.text("tools.clip.export_format")
                        }
                        // 格式：三档（WAV / 原样流复制 / WAV 去背景音乐）。去背景音乐由
                        // 一次性分离子进程承接，选项必须可达，否则后端整条链路没有入口。
                        FxComboBox {
                            id: formatBox
                            objectName: "clipExportFormatBox"
                            Layout.fillWidth: true
                            Layout.preferredHeight: Shell.theme.controlHeightSm
                            model: [panel.text("tools.clip.format_wav"),
                                    panel.text("tools.clip.format_stream"),
                                    panel.text("tools.clip.format_wav_separated")]
                            currentIndex: Shell.clip.exportFormat === "stream" ? 1
                                          : Shell.clip.exportFormat === "wav_separated" ? 2 : 0
                            label: model[currentIndex]
                            accessibleName: panel.text("tools.clip.export_format")
                            onActivated: function (index) {
                                Shell.clip.setExportFormat(index === 0 ? "wav"
                                                           : index === 1 ? "stream" : "wav_separated")
                            }
                        }
                        // 去背景音乐：未配置环境时给「去哪儿配」，配置后给预计耗时。
                        Text {
                            objectName: "clipSeparationHint"
                            Layout.fillWidth: true
                            visible: Shell.clip.exportFormat === "wav_separated" && !Shell.clip.separationConfigured
                            text: panel.text("tools.clip.separation.hint")
                            textFormat: Text.PlainText
                            color: Shell.theme.warning
                            font.pixelSize: Shell.theme.fontMicro
                            wrapMode: Text.WordWrap
                        }
                        Text {
                            objectName: "clipSeparationEstimate"
                            Layout.fillWidth: true
                            visible: Shell.clip.exportFormat === "wav_separated" && Shell.clip.separationConfigured
                            text: Shell.clip.separationEstimateLabel
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: Shell.theme.fontMicro
                            wrapMode: Text.WordWrap
                        }
                        // 3c：当前到底会用哪个模型 + 一条直达设置的下拉入口
                        //（用户反馈「在界面里找不到在哪里选模型」，这里就地给出口）。
                        RowLayout {
                            objectName: "clipSeparationUses"
                            Layout.fillWidth: true
                            visible: Shell.clip.exportFormat === "wav_separated"
                            spacing: Shell.theme.spaceSm
                            Text {
                                objectName: "clipSeparationUsesLabel"
                                Layout.fillWidth: true
                                text: Shell.clip.separationConfigured ? panel.separationUsesLabel() : ""
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontMicro
                                elide: Text.ElideRight
                            }
                            FxButton {
                                objectName: "clipSeparationChange"
                                label: panel.text(Shell.clip.separationConfigured ? "tools.clip.separation.change" : "settings.title")
                                compact: true
                                onActivated: {
                                    Shell.settings.section = 3
                                    Shell.openSettings()
                                    Shell.settings.requestSeparationFocus()
                                }
                            }
                        }
                        // 命名
                        FieldLabel {
                            text: panel.text("tools.clip.export_naming")
                        }
                        FxSegmented {
                            id: namingSeg
                            Layout.fillWidth: true
                            labels: [panel.text("tools.clip.naming_auto"), panel.text("tools.clip.naming_source")]
                            currentIndex: Shell.clip.exportNaming === "auto" ? 0 : 1
                            stretch: true
                            interactive: !Shell.clip.busy
                            onActivated: function (index) {
                                Shell.clip.setExportNaming(index === 0 ? "auto" : "source")
                            }
                        }
                        // 前缀
                        FieldLabel {
                            text: panel.text("tools.clip.export_prefix")
                        }
                        FxTextField {
                            Layout.fillWidth: true
                            Layout.preferredHeight: Shell.theme.controlHeightSm
                            text: Shell.clip.exportPrefix
                            onEditingFinished: Shell.clip.setExportPrefix(text)
                        }
                        // 导出时写 .list 清单：打标页的台词来源，勾了才有清单文件。
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            FxSwitch {
                                objectName: "clipWriteListSwitch"
                                checked: Shell.clip.exportWriteList
                                enabled: !Shell.clip.busy
                                accessibleName: panel.text("tools.clip.write_list")
                                onToggled: function (on) { Shell.clip.setExportWriteList(on) }
                            }
                            Text {
                                Layout.fillWidth: true
                                text: panel.text("tools.clip.write_list")
                                textFormat: Text.PlainText
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontCaption
                                wrapMode: Text.WordWrap
                            }
                        }
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.topMargin: 2
                            implicitHeight: 1
                            color: Shell.theme.border
                        }
                        // 本次导出（逐文件名结果）
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            FieldLabel { Layout.fillWidth: true; text: panel.text("tools.clip.exported") }
                            Text {
                                visible: Shell.clip.jobPhase === "done" && Shell.clip.exportedCount > 0
                                text: String(Shell.clip.exportedCount)
                                textFormat: Text.PlainText
                                color: Shell.theme.success
                                font.pixelSize: 11
                                font.family: "Consolas"
                            }
                        }
                        ListView {
                            objectName: "clipExportedFiles"
                            visible: Shell.clip.exportedFiles.length > 0
                            Layout.fillWidth: true
                            Layout.preferredHeight: Math.min(72, Shell.clip.exportedFiles.length * 16)
                            clip: true
                            model: Shell.clip.exportedFiles
                            delegate: Text {
                                required property string modelData
                                width: ListView.view.width
                                text: modelData
                                textFormat: Text.PlainText
                                color: Shell.theme.success
                                font.pixelSize: 11
                                font.family: "Consolas"
                                elide: Text.ElideMiddle
                            }
                        }
                        // 逐文件名失败结果（成功与失败都逐条列出）
                        ListView {
                            objectName: "clipExportFailures"
                            visible: Shell.clip.exportFailures.length > 0
                            Layout.fillWidth: true
                            Layout.preferredHeight: Math.min(66, Shell.clip.exportFailures.length * 22)
                            clip: true
                            model: Shell.clip.exportFailures
                            delegate: RowLayout {
                                required property int index
                                required property var modelData
                                objectName: "clipExportFailure" + index
                                width: ListView.view.width
                                spacing: 6
                                Text {
                                    Layout.fillWidth: true
                                    text: modelData.filename
                                    textFormat: Text.PlainText
                                    color: Shell.theme.failure
                                    font.pixelSize: 11
                                    elide: Text.ElideMiddle
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: modelData.reason
                                    textFormat: Text.PlainText
                                    color: Shell.theme.textSecondary
                                    font.pixelSize: 11
                                    elide: Text.ElideRight
                                }
                            }
                        }
                        // 进度
                        Rectangle {
                            visible: Shell.clip.busy
                            Layout.fillWidth: true
                            Layout.preferredHeight: 4
                            radius: 2
                            color: Shell.theme.surfaceAlt
                            Rectangle {
                                width: parent.width * Shell.clip.progress
                                height: parent.height
                                radius: 2
                                color: Shell.theme.accent
                            }
                        }
                        Text {
                            visible: Shell.clip.queued
                            text: panel.text("tools.clip.queued")
                            color: Shell.theme.accent
                            font.pixelSize: Shell.theme.fontMicro
                        }
                        Text {
                            Layout.fillWidth: true
                            visible: Shell.clip.jobStage !== ""
                            text: Shell.clip.jobStage
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: 10
                        }
                        Item { Layout.fillWidth: true; Layout.fillHeight: true }
                    }
                }
                // 底部动作：打开导出位置 + 导出勾选段（+ 取消）
                Item {
                    Layout.fillWidth: true
                    implicitHeight: 50
                    Rectangle {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        height: 1
                        color: Shell.theme.border
                    }
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 12
                        anchors.rightMargin: 12
                        spacing: 8
                        FxButton {
                            objectName: "clipOpenLocation"
                            Layout.fillWidth: true
                            compact: true
                            label: panel.text("tools.clip.open_location")
                            enabled: Shell.clip.exportFolder !== ""
                            onActivated: Shell.openLocalPath(Shell.clip.exportFolder)
                        }
                        PrimaryButton {
                            objectName: "clipExport"
                            Layout.fillWidth: true
                            label: panel.text("tools.clip.export")
                            enabled: Shell.clip.currentName !== "" && !Shell.clip.busy
                            onActivated: Shell.clip.exportChecked()
                        }
                    }
                    FxButton {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.leftMargin: 12
                        anchors.rightMargin: 12
                        anchors.top: parent.top
                        anchors.topMargin: 2
                        visible: Shell.clip.busy
                        compact: true
                        label: panel.text("tools.migration.cancel")
                        onActivated: Shell.clip.cancel()
                    }
                }
            }
        }
    }

    // 快捷键（任务 D · M4 第一批）：文本框有焦点时整组让键，动作全部落在
    // ClipToolController / VideoPreviewItem 的 Q_INVOKABLE 上，QML 里没有编辑逻辑。
    Shortcut {
        objectName: "clipKeyPlay"
        sequence: "Space"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.currentName !== ""
        onActivated: video.toggle()
    }
    Shortcut {
        objectName: "clipKeyLeft"
        sequence: "Left"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.currentName !== ""
        onActivated: Shell.clip.nudgePlayhead(-100)
    }
    Shortcut {
        objectName: "clipKeyRight"
        sequence: "Right"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.currentName !== ""
        onActivated: Shell.clip.nudgePlayhead(100)
    }
    Shortcut {
        objectName: "clipKeyPrevSegment"
        sequence: "Shift+Left"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.currentName !== ""
        onActivated: Shell.clip.jumpToSegment(-1)
    }
    Shortcut {
        objectName: "clipKeyNextSegment"
        sequence: "Shift+Right"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.currentName !== ""
        onActivated: Shell.clip.jumpToSegment(1)
    }
    Shortcut {
        objectName: "clipKeyHome"
        sequence: "Home"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.currentName !== ""
        onActivated: Shell.clip.seekPlayhead(0)
    }
    Shortcut {
        objectName: "clipKeyEnd"
        sequence: "End"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.currentName !== ""
        onActivated: Shell.clip.seekPlayhead(Shell.clip.durationMs)
    }
    Shortcut {
        objectName: "clipKeyDelete"
        sequence: "Delete"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.selected >= 0
        onActivated: Shell.clip.deleteSelected()
    }
    Shortcut {
        objectName: "clipKeyUndo"
        sequence: "Ctrl+Z"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.canUndo
        onActivated: Shell.clip.undo()
    }
    Shortcut {
        objectName: "clipKeyRedo"
        sequence: "Ctrl+Y"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.canRedo
        onActivated: Shell.clip.redo()
    }
    Shortcut {
        objectName: "clipKeyInPoint"
        sequence: "I"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.selected >= 0
        onActivated: Shell.clip.setInPoint(Shell.clip.playheadMs)
    }
    Shortcut {
        objectName: "clipKeyOutPoint"
        sequence: "O"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.selected >= 0
        onActivated: Shell.clip.setOutPoint(Shell.clip.playheadMs)
    }
    Shortcut {
        objectName: "clipKeyExport"
        sequence: "Ctrl+S"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.currentName !== "" && !Shell.clip.busy
        onActivated: Shell.clip.exportChecked()
    }
    Shortcut {
        objectName: "clipKeyApplySilence"
        sequence: "Ctrl+E"
        enabled: panel.visible && panel.enabled && !panel.typingText && Shell.clip.silenceProposals.length > 0
        onActivated: Shell.clip.applySilenceProposals()
    }
    Shortcut {
        objectName: "clipKeyEscape"
        sequence: "Esc"
        enabled: panel.visible && panel.enabled && !panel.typingText && (Shell.clip.selected >= 0 || panel.trimDrag !== null)
        onActivated: Shell.clip.cancelGestureOrClearSelection()
    }

    Component.onCompleted: {
        if (!Shell.clip.loaded) Shell.clip.reloadLibrary()
    }
}
