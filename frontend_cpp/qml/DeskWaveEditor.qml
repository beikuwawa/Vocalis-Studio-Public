import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: editor
    objectName: "deskWaveEditor"
    property alias waveModel: model
    readonly property string sourceKey: model.sourceKey
    readonly property int sampleRate: model.sampleRate
    readonly property real frameCount: model.frameCount
    readonly property real selectionStart: model.selectFirst
    readonly property real selectionEnd: model.selectEnd
    readonly property var operations: model.operations
    readonly property bool ready: model.frameCount > 0 && !model.loading
    readonly property bool hasSelection: model.selectEnd > model.selectFirst
    readonly property real span: Math.max(1, model.viewEnd - model.viewFirst)
    property bool snapEnabled: false
    property bool loopEnabled: false
    signal draftUpdated(string sourceKey, var state)
    function activateSource(key, path, state, rate, channels, frames, gainDb) {
        wheelCommit.stop()
        const s = state || {}
        snapEnabled = Boolean(s.snap)
        loopEnabled = Boolean(s.loop)
        model.activate(key || "", path || "", s, rate || 0, channels || 0, frames || 0, gainDb || 0)
    }
    function snapshot() {
        const s = model.snapshot()
        s.snap = snapEnabled
        s.loop = loopEnabled
        return s
    }
    function commitState() {
        if (model.sourceKey && ready)
            draftUpdated(model.sourceKey, snapshot())
    }
    function stop() { model.stop() }
    function clip(value, a, b) { return Math.max(a, Math.min(b, value)) }
    function frameAt(pixel) {
        return clip(Math.round(model.viewFirst + pixel * span / Math.max(1, plot.width)), 0, model.frameCount)
    }
    function endpoint(pixel) {
        const frame = frameAt(pixel)
        return snapEnabled ? model.snap(frame, Math.ceil(span * 6 / Math.max(1, plot.width))) : frame
    }
    function xAt(frame) { return (frame - model.viewFirst) / span * plot.width }
    function timeLabel(frame, precision) {
        if (!model.sampleRate) return "—"
        const sec = Math.max(0,frame) / model.sampleRate
        const minute = Math.floor(sec / 60)
        const tail = (sec - minute * 60).toFixed(precision)
        return minute + ":" + (Number(tail) < 10 ? "0" : "") + tail
    }
    function zoom(frac, factor) {
        const remaining = model.frameCount
        const newSpan = clip(Math.round(span * factor), Math.min(8,remaining), remaining)
        model.view(Math.round(model.viewFirst + (span-newSpan)*frac), newSpan)
    }
    function finishEdit() {
        gesture.forceActiveFocus()
        commitState()
    }
    function operate(action) { model.apply(action); finishEdit() }
    function undoEdit() { model.undo(); finishEdit() }
    function redoEdit() { model.redo(); finishEdit() }
    onVisibleChanged: if (!visible) stop()
    DeskWaveModel { id: model }
    Timer { id: wheelCommit; interval: 120; onTriggered: editor.commitState() }
    component Label: Text {
        color: Shell.theme.textSecondary
        font.pixelSize: Shell.theme.fontMicro
        textFormat: Text.PlainText
    }
    component Action: DeskGlassButton { compact: true }
    // ：白卡内自上而下 = 时间刻度行 → 波形（总览条 + 主波形）→ 动作行
    ColumnLayout {
        anchors.fill: parent
        spacing: 7
        // 顶部时间刻度行：刻度由 view/sampleRate 计算，无素材时自然为空
        Item {
            id: ruler
            Layout.fillWidth: true; Layout.preferredHeight: 20
            clip: true
            // Compute one coherent tick range. During restore viewEnd can
            // notify before the old one-frame step has been recomputed.
            readonly property var ticks: {
                const start = model.viewFirst
                const end = model.viewEnd
                if (!editor.ready || end <= start || width <= 0) return {first: 0, step: 1, count: 0}
                const ideal = (end - start) * 94 / width
                const base = Math.pow(10, Math.floor(Math.log10(ideal)))
                const ratio = ideal / base
                const step = Math.max(1, Math.round((ratio <= 1 ? 1 : ratio <= 2 ? 2 : ratio <= 5 ? 5 : 10) * base))
                const first = Math.ceil(start / step) * step
                return {first: first, step: step, count: Math.max(0, Math.floor((end - first) / step) + 1)}
            }
            Repeater {
                model: ruler.ticks.count
                delegate: Item {
                    required property int index
                    readonly property real frame: ruler.ticks.first + index*ruler.ticks.step
                    x: editor.xAt(frame); height: ruler.height
                    Rectangle { width: 1; height: 5; anchors.bottom: parent.bottom; color: Shell.theme.borderStrong }
                    Label {
                        x: 3
                        text: ruler.ticks.step < editor.sampleRate/1000 ? Math.round(frame) + " 帧" :
                              editor.timeLabel(frame, ruler.ticks.step >= editor.sampleRate ? 0 : ruler.ticks.step >= editor.sampleRate/10 ? 1 : 3)
                    }
                }
            }
            // 稿子空态也保留时间刻度尺（0:00–0:03），避免整块留白被误读为加载失败
            Row {
                anchors.fill: parent
                visible: !editor.ready
                Repeater {
                    model: 4
                    delegate: Text {
                        required property int index
                        width: ruler.width / 4
                        text: "0:0" + index
                        textFormat: Text.PlainText
                        color: Shell.theme.textDisabled
                        font.family: "Cascadia Mono, Consolas"
                        font.pixelSize: 9
                        horizontalAlignment: index === 3 ? Text.AlignRight : Text.AlignLeft
                    }
                }
            }
        }
        // 总览条：有波形数据时才出现，空态不占位也不画空条
        Rectangle {
            id: overview
            visible: editor.ready
            Layout.fillWidth: true; Layout.preferredHeight: 30
            color: Qt.alpha(Shell.theme.surfaceAlt, .62); border.color: Shell.theme.border
            radius: Shell.theme.radiusSm
            DeskWaveItem {
                anchors.fill: parent; anchors.margins: 1; model: editor.waveModel; overview: true
                waveColor: Shell.theme.borderStrong; baselineColor: Shell.theme.border
            }
            Rectangle {
                id: thumb
                x: overview.width * model.viewFirst / Math.max(1, model.frameCount)
                width: overview.width * editor.span / Math.max(1, model.frameCount)
                height: parent.height; color: Qt.alpha(Shell.theme.accent, 0.09)
                border.width: 1; border.color: Shell.theme.accent
                visible: editor.ready
            }
            MouseArea {
                anchors.fill: parent; enabled: editor.ready; preventStealing: true
                cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
                property real offset: 0
                onPressed: function(mouse) {
                    const at = mouse.x / width * model.frameCount
                    offset = at >= model.viewFirst && at < model.viewEnd ? at-model.viewFirst : editor.span/2
                    model.view(Math.round(at-offset), editor.span)
                }
                onPositionChanged: function(mouse) { if (pressed) model.view(Math.round(mouse.x/width*model.frameCount-offset), editor.span) }
                onReleased: editor.commitState()
                Accessible.name: "波形总览与可拖视窗"
            }
        }
        // 主波形区
        Rectangle {
            id: plot
            objectName: "deskDetailWave"
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 70
            color: Shell.theme.surface; border.color: Shell.theme.border
            radius: Shell.theme.radiusMd
            clip: true
            DeskWaveItem {
                anchors.fill: parent; model: editor.waveModel
                waveColor: Shell.theme.accent; baselineColor: Shell.theme.border
            }
            Label {
                anchors.centerIn: parent
                visible: !editor.ready
                text: model.loading ? "正在读取素材波形…" : (model.error || "从素材暂存中选择音频")
            }
            Rectangle {
                visible: editor.hasSelection
                x: editor.xAt(model.selectFirst)
                width: (model.selectEnd-model.selectFirst)*plot.width/editor.span
                height: plot.height; color: Qt.alpha(Shell.theme.accent, 0.16)
            }
            Repeater {
                model: editor.hasSelection ? 2 : 0
                delegate: Rectangle {
                    required property int index
                    x: editor.xAt(index === 0 ? editor.selectionStart : editor.selectionEnd)-1
                    width: 2; height: plot.height; color: Shell.theme.accentPressed
                    Rectangle { x: -2; width: 6; height: 15; radius: 2; color: Shell.theme.accentPressed }
                }
            }
            Rectangle {
                visible: editor.ready && model.playhead >= model.viewFirst && model.playhead < model.viewEnd
                x: editor.xAt(model.playhead); width: 1; height: parent.height
                color: Shell.theme.text
            }
            Rectangle {
                objectName: "deskHoverCursor"
                visible: editor.ready && gesture.containsMouse
                x: gesture.mouseX - width / 2
                width: 2; height: parent.height
                color: "#f5c400"
            }
            MouseArea {
                id: gesture
                anchors.fill: parent; enabled: editor.ready
                hoverEnabled: true; focus: true
                acceptedButtons: Qt.LeftButton | Qt.MiddleButton; preventStealing: true
                cursorShape: panning ? Qt.ClosedHandCursor : Qt.CrossCursor
                property real anchor: 0
                property real originX: 0
                property real originFrame: 0
                property bool panning: false
                property bool pendingClick: false
                property real moveLength: 0
                property bool moving: false
                onPressed: function(mouse) {
                    forceActiveFocus()
                    originX=mouse.x; originFrame=model.viewFirst
                    moveLength = 0; moving = false
                    panning=mouse.button === Qt.MiddleButton || Boolean(mouse.modifiers & Qt.AltModifier)
                    pendingClick = !panning && !editor.hasSelection
                    if (panning) return
                    if (pendingClick) return
                    if (editor.hasSelection && Math.abs(mouse.x-editor.xAt(model.selectFirst)) < 9)
                        anchor=model.selectEnd
                    else if (editor.hasSelection && Math.abs(mouse.x-editor.xAt(model.selectEnd)) < 9)
                        anchor=model.selectFirst
                    else if (mouse.x > editor.xAt(model.selectFirst) && mouse.x < editor.xAt(model.selectEnd)) {
                        anchor = model.selectFirst
                        moveLength = model.selectEnd - anchor
                        return
                    } else anchor=editor.endpoint(mouse.x)
                    model.select(anchor, editor.endpoint(mouse.x))
                }
                function updateSelection(pixel, released) {
                    if (pendingClick) {
                        if (Math.abs(pixel - originX) < 1) {
                            if (released) model.playAt(editor.frameAt(pixel), editor.loopEnabled)
                            return
                        }
                        pendingClick = false
                        anchor = editor.endpoint(originX)
                    }
                    if (!moveLength) {
                        model.select(anchor, editor.endpoint(pixel))
                        return
                    }
                    const dx = pixel - originX
                    if (!moving && Math.abs(dx) < Qt.styleHints.startDragDistance) {
                        if (released) {
                            const point = editor.endpoint(pixel)
                            model.select(point, point)
                        }
                        return
                    }
                    moving = true
                    const start = Math.min(editor.endpoint(editor.xAt(anchor) + dx), editor.frameCount - moveLength)
                    model.select(start, start + moveLength)
                }
                onPositionChanged: function(mouse) {
                    if (!pressed) return
                    if (panning) model.view(Math.round(originFrame-(mouse.x-originX)*editor.span/width),editor.span)
                    else updateSelection(mouse.x, false)
                }
                onReleased: function(mouse) {
                    if (!panning) updateSelection(mouse.x, true)
                    if (!pendingClick) editor.commitState()
                    panning = pendingClick = false
                }
                onCanceled: {
                    if (!pendingClick) editor.commitState()
                    panning = pendingClick = false
                }
                onWheel: function(wheel) {
                    const horizontal = wheel.angleDelta.x || (wheel.modifiers & Qt.ShiftModifier ? wheel.angleDelta.y : 0)
                    if (horizontal) model.view(Math.round(model.viewFirst-horizontal/120*editor.span/5),editor.span)
                    else editor.zoom(editor.clip(wheel.x/width,0,1), Math.pow(0.76,wheel.angleDelta.y/120))
                    wheel.accepted=true; wheelCommit.restart()
                }
                Keys.onPressed: function(event) {
                    if (event.key === Qt.Key_Space && !event.modifiers) {
                        if (!event.isAutoRepeat) model.togglePlayback(editor.loopEnabled)
                    }
                    else if (event.matches(StandardKey.Undo)) editor.undoEdit()
                    else if (event.matches(StandardKey.Redo)) editor.redoEdit()
                    else return
                    event.accepted=true
                }
                Accessible.name: "无选区时单击定位试听，空格播放或暂停，拖动框选，拖动选区内部移动选区，滚轮缩放，中键或 Alt 拖动平移"
            }
            MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.RightButton
                onClicked: plotMenu.popup()
            }
        }
        Label { visible: editor.ready && model.error.length > 0; text: model.error; color: Shell.theme.danger; wrapMode: Text.Wrap; Layout.fillWidth: true }
        // 选区读数：有波形数据时才显示，无数据不占位
        RowLayout {
            visible: editor.ready
            Layout.fillWidth: true
            Label { text: "起点  " + editor.timeLabel(model.selectFirst,3); Layout.fillWidth: true }
            Label { text: "终点  " + editor.timeLabel(model.selectEnd,3); Layout.fillWidth: true }
            Label { text: "选区时长  " + editor.timeLabel(model.selectEnd-model.selectFirst,3); Layout.fillWidth: true }
        }
        // 动作行：▶ 播放 → 适应窗口 → 裁剪 → 淡入淡出 → 撤销 / 重做
        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.max(implicitHeight, Shell.theme.controlHeightSm)
            spacing: 5
            Action {
                objectName: "deskPlay"; label: (model.playing ? "■ " : "▶ ") + "播放"
                enabled: editor.ready
                onActivated: { gesture.forceActiveFocus(); model.togglePlayback(editor.loopEnabled) }
            }
            Action {
                label: "适应窗口"; enabled: editor.ready
                onActivated: { model.view(0, model.frameCount); editor.commitState() }
            }
            Action {
                objectName: "deskCrop"
                label: "裁剪"
                enabled: editor.hasSelection
                ToolTip.delay: 400
                ToolTip.visible: hovered
                ToolTip.text: qsTr("保留选区，裁去两端")
                onActivated: editor.operate("keep")
            }
            Action {
                label: "淡入淡出"; enabled: editor.hasSelection
                onActivated: fadeMenu.popup()
            }
            Action { label: "撤销"; enabled: model.canUndo; onActivated: editor.undoEdit() }
            Action { label: "重做"; enabled: model.canRedo; onActivated: editor.redoEdit() }
            Item { Layout.fillWidth: true }
            Row {
                Layout.alignment: Qt.AlignVCenter
                height: Shell.theme.controlHeightSm
                spacing: 4
                FxSwitch {
                    objectName: "deskLoop"
                    anchors.verticalCenter: parent.verticalCenter
                    accessibleName: "循环试听"
                    checked: editor.loopEnabled
                    onToggled: function(on) {
                        editor.loopEnabled = on
                        if (model.playing) { model.stop(); model.togglePlayback(on) }
                        editor.commitState()
                    }
                }
                Label { text: "循环试听"; anchors.verticalCenter: parent.verticalCenter }
            }
            Row {
                Layout.alignment: Qt.AlignVCenter
                height: Shell.theme.controlHeightSm
                spacing: 4
                FxSwitch {
                    objectName: "deskSnap"
                    anchors.verticalCenter: parent.verticalCenter
                    accessibleName: "零交叉吸附"
                    checked: editor.snapEnabled
                    onToggled: function(on) { editor.snapEnabled = on; editor.commitState() }
                }
                Label { text: "零交叉"; anchors.verticalCenter: parent.verticalCenter }
            }
        }
        Menu {
            id: fadeMenu
            MenuItem {
                text: "淡入"
                onTriggered: editor.operate("fade_in")
            }
            MenuItem {
                text: "淡出"
                onTriggered: editor.operate("fade_out")
            }
        }
        Menu {
            id: plotMenu
            MenuItem {
                text: "循环试听"
                checkable: true
                checked: editor.loopEnabled
                onTriggered: {
                    editor.loopEnabled = !editor.loopEnabled
                    if (model.playing) { model.stop(); model.togglePlayback(editor.loopEnabled) }
                    editor.commitState()
                }
            }
            MenuItem {
                text: "零交叉吸附"
                checkable: true
                checked: editor.snapEnabled
                onTriggered: { editor.snapEnabled = !editor.snapEnabled; editor.commitState() }
            }
        }
    }
}
