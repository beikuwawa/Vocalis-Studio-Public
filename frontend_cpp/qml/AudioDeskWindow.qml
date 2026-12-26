import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import QtQuick.Controls.Basic
import QtQuick.Dialogs as Dialogs
import Vocalis 1.0

// 音频调度台
Window {
    id: desk
    objectName: "audioDeskWindow"
    required property Window hostWindow
    transientParent: hostWindow
    flags: Qt.Tool | Qt.FramelessWindowHint
    modality: Qt.NonModal
    visible: false
    title: qsTr("音频调度台")
    // 透明边距：给入场缩放/101% 回弹与软阴影留空间（原生区域点击穿透）
    readonly property int motionRoom: Math.max(32, Math.ceil(Math.max(width, height) * .01) + 20)
    width: 1180 + 64
    height: 720 + 64
    minimumWidth: 900 + 64
    minimumHeight: 560 + 64
    color: "transparent"

    DeskGlassHost { id: glass; objectName: "audioDeskGlass"; window: desk; outlineItem: frame }
    readonly property real outlineRadius: glass.cornerRadius
    property string motionState: "hidden"
    property real popScale: 1
    property real popOpacity: 0
    property real motionOffset: 0
    property point direction: Qt.point(0, -1)
    property point scalePivot: Qt.point(width / 2, height / 2)

    readonly property var api: Shell.audioDesk
    property var materials: []
    property var activeMaterial: ({})
    property var pending: ({})
    readonly property bool activeWriting: writing(activeMaterial.id)

    function writing(materialId) {
        if (!materialId) return false
        for (const id in pending)
            if (pending[id].writing === materialId) return true
        return false
    }
    property string savingCopy: ""
    property var changes: ({})
    property var unsavedByProject: ({})
    property var selectionByProject: ({})
    property string scope: ""
    property var confirmation: null
    property string statusText: ""
    // 右卡动作行下方的素材摘要：来源 / 时长 / 采样率，全部来自真实素材字段
    readonly property string materialSummary: {
        const m = activeMaterial
        if (!m || !(m.id || "")) return ""
        const parts = []
        if (m.source && m.source.item_id)
            parts.push(qsTr("来源音轨") + " · " + (m.source.filename || m.source.item_id))
        else if (m.path)
            parts.push(String(m.path))
        const frames = wave.ready && wave.sourceKey === m.id ? wave.frameCount : m.frames
        if (I18n.language !== "" && m.sample_rate > 0 && frames > 0)
            parts.push(I18n.text("production.batch.duration", {seconds: Number(frames / m.sample_rate).toFixed(2)}))
        if (m.sample_rate > 0)
            parts.push(Number(m.sample_rate / 1000).toFixed(1) + " kHz")
        return parts.join(" · ")
    }
    property bool firstOpen: true
    property bool listed: false
    property int panel: 0
    property bool syncing: false

    function call(op, payload, callback) {
        const id = api.request("desk.media." + op, payload)
        if (!id) {
            statusText = qsTr("调度台未连接到制作项目，请返回制作页后重试")
            return ""
        }
        const requests = Object.assign({}, pending)
        requests[id] = {done:callback, writing:(op === "commit" || op === "overwrite") ? payload.material_id : ""}
        pending = requests
        return id
    }
    function list() {
        call("list", {}, function(data) {
            listed = true
            const edits = unsavedByProject[scope] || {}
            materials = (data.materials || []).map(function(m) {
                if (edits[m.id] && edits[m.id].expected_file_version !== m.file_version) delete edits[m.id]
                const merged = Object.assign({}, m, edits[m.id] || {})
                if (merged.editor_state && merged.editor_state.operations)
                    merged.operations = merged.editor_state.operations
                return merged
            })
            if (visible && motionState !== "closing" && !activeMaterial.id && materials.length)
                selectMaterial(materials.find(m => m.id === selectionByProject[scope]) || materials[0])
            changes = Object.assign({}, edits)
            if (Object.keys(changes).length) flush()
        })
    }
    function selectMaterial(m) {
        if ((activeMaterial.id || "") === (m.id || "") && activeMaterial.path === m.path) return
        flush()
        activate(m)
    }
    function activate(m) {
        syncing = true
        activeMaterial = m
        wave.activateSource(m.id || "", m.path || "", m.editor_state || {operations:m.operations || []},
                            m.sample_rate || 0, m.channels || 0, m.frames || 0, m.gain_db || 0)
        syncing = false
    }
    function upsert(m) {
        let rows = materials.slice()
        const index = rows.findIndex(function(row) { return row.id === m.id })
        if (index < 0) rows.push(m)
        else rows[index] = m
        materials = rows
        return m
    }
    function remember(id, field, state) {
        if (syncing || !id || id !== activeMaterial.id) return
        const edits = unsavedByProject[scope] || {}
        const previous = edits[id]
        let patch = Object.assign({expected_file_version:activeMaterial.file_version},
            previous && previous.expected_file_version === activeMaterial.file_version ? previous : {})
        patch[field] = state
        changes[id] = patch
        edits[id] = patch
        unsavedByProject[scope] = edits
        const m = Object.assign({}, activeMaterial, patch)
        if (field === "editor_state") m.operations = state.operations || []
        activeMaterial = m
        // Only commit drafts on edit gestures. Playback ticks never enter this path.
        saveDraft.restart()
    }
    function flush() {
        saveDraft.stop()
        for (const id in changes) {
            const patch = changes[id]
            if (id === activeMaterial.id) upsert(activeMaterial)
            const scopeAtSave = scope
            call("draft", Object.assign({material_id:id},patch), function() {
                const edits = unsavedByProject[scopeAtSave] || {}
                if (edits[id] === patch) delete edits[id]
                if (Object.keys(edits).length === 0) delete unsavedByProject[scopeAtSave]
            })
        }
        changes = ({})
    }
    function receive(m) {
        if (m) { upsert(m); selectMaterial(m); statusText = "" }
    }
    function addFile(url) {
        const path = api.localPath(url)
        if (path) call("add_file", {path:path}, function(data) { receive(data.material) })
    }
    function dragMaterial(row) {
        // Flushing an edit can replace the ListView delegate during this gesture.
        const m = row.id === activeMaterial.id ? activeMaterial : row
        if (writing(m.id)) {
            statusText = qsTr("此素材正在写入音轨，请稍后再拖动")
            return
        }
        flush()
        if (!api.beginDrag(shelf, "material", {material_id:m.id, file_version:m.file_version,
                                               operations:m.operations || []}))
            statusText = qsTr("未放入音轨。请拖到未锁定的目标波形上。")
    }
    function commitMaterial(material, target, overwrite) {
        flush()
        const data = {material_id:material.material_id, target:target, confirm_overwrite:overwrite,
                      expected_file_version:material.file_version, operations:material.operations || []}
        statusText = qsTr("已收到，正在写入音轨…")
        call("commit", data, function(result) {
            if (result.material && result.material.source && result.material.source.item_id === target.item_id
                && result.material.source.language === target.language) {
                upsert(result.material)
                if (activeMaterial.id === result.material.id) activate(result.material)
            }
            statusText = qsTr("已写入") + " " + target.filename
        })
    }
    function prepareDrop(material, slot) {
        flush()
        statusText = qsTr("正在核对目标音轨…")
        call("target", slot, function(data) {
            if (data.requires_confirmation) {
                ask(qsTr("替换目标槽的当前音轨？"), data.target.filename,
                    function(){ commitMaterial(material, data.target, true) })
            } else commitMaterial(material, data.target, false)
        })
    }
    function ask(title, detail, action) {
        if (confirmation) {
            statusText = qsTr("请先处理当前确认，再重新操作")
            return
        }
        confirmation = {title:title,detail:detail,action:action}
        confirmPopup.open()
    }
    function saveAsNew() {
        const m = activeMaterial
        if (!m.id || savingCopy) return
        flush()
        savingCopy = call("save_as", {material_id:m.id, expected_file_version:m.file_version,
                                      operations:m.operations || []}, function(data) {
            upsert(data.material)
            statusText = qsTr("已添加到素材暂存 · %1").arg(data.material.name)
        })
        if (savingCopy) statusText = qsTr("正在另存 WAV…")
    }
    function overwriteBound() {
        const m = activeMaterial
        if (!m.source || !m.source.item_id || m.source.read_only) return
        ask(qsTr("替换原音轨？"), [m.source.language,m.source.filename || m.source.item_id].join(" · "), function() {
            flush()
            statusText = qsTr("正在保存…")
            call("overwrite", {material_id:m.id,confirm_overwrite:true,expected_source:m.source,
                               expected_file_version:m.file_version,operations:m.operations || []}, function(data) {
                if (data.material) {
                    upsert(data.material)
                    if (activeMaterial.id === m.id) activate(data.material)
                }
                statusText = qsTr("已更新原音轨")
            })
        })
    }
    function resetProject() {
        // Outstanding requests are scoped to the previous project's path and ID.
        saveDraft.stop()
        if (scope && activeMaterial.id) selectionByProject[scope] = activeMaterial.id
        scope = JSON.stringify([Shell.client.openedPath,Shell.client.openedProjectId])
        pending = ({})
        changes = ({})
        confirmation = null
        confirmPopup.close()
        savingCopy = ""
        importDialog.close()
        activate({})
        materials = []
        statusText = ""
        listed = false
        if (visible) dismiss()
    }
    Timer { id: saveDraft; interval: 280; onTriggered: desk.flush() }
    onClosing: function(close) {
        close.accepted = false
        dismiss()
    }
    Component.onCompleted: scope = JSON.stringify([Shell.client.openedPath,Shell.client.openedProjectId])
    function findEntry(item) {
        if (!item || !item.visible) return null
        if (item.objectName === "productionAudioDesk") return item
        for (const child of item.children) {
            const found = findEntry(child)
            if (found) return found
        }
        return null
    }
    function aimAtEntry() {
        const entry = findEntry(hostWindow.contentItem)
        const at = entry ? entry.mapToGlobal(entry.width / 2, entry.height / 2)
                         : hostWindow.contentItem.mapToGlobal(hostWindow.width / 2, 0)
        const dx = at.x - (desk.x + width / 2), dy = at.y - (desk.y + height / 2)
        const distance = Math.max(1, Math.hypot(dx, dy))
        direction = Qt.point(dx / distance, dy / distance)
        scalePivot = Qt.point(frame.width * (.5 + .36 * direction.x), frame.height * (.5 + .36 * direction.y))
    }
    function present() {
        if (visible && (motionState === "open" || motionState === "opening")) {
            raise()
            requestActivate()
            return
        }
        closingMotion.stop()
        if (firstOpen) {
            width = Math.min(width, hostWindow.width + 2 * motionRoom)
            height = Math.min(height, hostWindow.height + 2 * motionRoom)
            x = Math.round(hostWindow.x + (hostWindow.width - width) / 2)
            y = Math.round(hostWindow.y + (hostWindow.height - height) / 2)
            firstOpen = false
        }
        aimAtEntry()
        if (!visible) {
            popScale = .94
            motionOffset = 20
            popOpacity = 0
        }
        motionState = "opening"
        glass.prepareToShow()
        show()
        raise()
        requestActivate()
        if (Shell.theme.animationsEnabled) openingMotion.start()
        else { popScale = 1; motionOffset = 0; popOpacity = 1; motionState = "open" }
        if (!listed) list()
        else if (activeMaterial.id && !wave.sourceKey) activate(activeMaterial)
        else if (!activeMaterial.id && materials.length)
            selectMaterial(materials.find(m => m.id === selectionByProject[scope]) || materials[0])
    }
    function dismiss() {
        if (!visible || motionState === "closing") return
        flush()
        wave.stop()
        if (wave.waveModel.loading) wave.activateSource("", "", {})
        openingMotion.stop()
        motionState = "closing"
        if (Shell.theme.animationsEnabled) closingMotion.start()
        else finishDismiss()
    }
    function finishDismiss() {
        if (motionState !== "closing") return
        hide()
        motionState = "hidden"
    }
    ParallelAnimation {
        id: openingMotion
        SequentialAnimation {
            NumberAnimation { target: desk; property: "popScale"; to: 1.01; duration: 164; easing.type: Easing.OutCubic }
            NumberAnimation { target: desk; property: "popScale"; to: 1; duration: 84; easing.type: Easing.InOutSine }
        }
        NumberAnimation { target: desk; property: "motionOffset"; to: 0; duration: 246; easing.type: Easing.OutCubic }
        NumberAnimation { target: desk; property: "popOpacity"; to: 1; duration: 184; easing.type: Easing.OutQuad }
        onFinished: if (desk.motionState === "opening") desk.motionState = "open"
    }
    ParallelAnimation {
        id: closingMotion
        NumberAnimation { target: desk; property: "popScale"; to: .956; duration: 135; easing.type: Easing.InQuad }
        NumberAnimation { target: desk; property: "motionOffset"; to: 10; duration: 135; easing.type: Easing.InQuad }
        NumberAnimation { target: desk; property: "popOpacity"; to: 0; duration: 135; easing.type: Easing.InQuad }
        onFinished: desk.finishDismiss()
    }
    Shortcut {
        sequence: "Escape"
        enabled: desk.visible
        onActivated: desk.dismiss()
    }
    Connections {
        target: desk.api
        function onLeavingProduction() { desk.dismiss() }
        function onProjectChanged() { desk.resetProject() }
        function onReplied(op, id, result, error) {
            const request = desk.pending[id]
            if (!request) return
            const requests = Object.assign({}, desk.pending)
            delete requests[id]
            desk.pending = requests
            if (id === desk.savingCopy) desk.savingCopy = ""
            if (error) { desk.statusText = error; return }
            if (request.done) request.done(result)
        }
        function onAssignRequested(material, target) { desk.prepareDrop(material, target) }
    }
    Dialogs.FileDialog {
        id: importDialog
        title: qsTr("选择音频素材")
        nameFilters: [qsTr("音频文件 (*.wav *.flac *.mp3 *.ogg *.m4a *.mp4 *.aac *.aif *.aiff *.opus)"), qsTr("所有文件 (*)")]
        onAccepted: desk.addFile(selectedFile)
    }
    // 覆盖确认：窗口内模态（沿用暖色弹窗外壳，29px 按钮）
    Dialog {
        id: confirmPopup
        objectName: "audioDeskConfirm"
        parent: desk.contentItem
        anchors.centerIn: parent
        modal: true
        dim: true
        width: Math.min(352, frame.width - 32)
        padding: 17
        closePolicy: Popup.CloseOnEscape
        Overlay.modal: Rectangle { color: Qt.rgba(48 / 255, 44 / 255, 40 / 255, 0.28) }
        background: Rectangle {
            radius: 12
            color: Shell.theme.surface
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: 11
            Text {
                Layout.fillWidth: true
                text: desk.confirmation ? desk.confirmation.title : ""
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: 13
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
            }
            Text {
                Layout.fillWidth: true
                text: desk.confirmation ? desk.confirmation.detail : ""
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: 12
                lineHeight: 1.6
                wrapMode: Text.Wrap
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Item { Layout.fillWidth: true }
                DeskGlassButton {
                    objectName: "audioDeskCancelWrite"
                    Layout.preferredHeight: 29
                    label: qsTr("取消")
                    onActivated: confirmPopup.close()
                }
                DeskGlassButton {
                    objectName: "audioDeskConfirmWrite"
                    Layout.preferredHeight: 29
                    emphasized: true
                    label: qsTr("确认替换")
                    onActivated: {
                        const job = desk.confirmation
                        desk.confirmation = null
                        confirmPopup.close()
                        if (job) job.action()
                    }
                }
            }
        }
        onAboutToHide: {
            if (desk.confirmation) desk.statusText = qsTr("已取消替换")
            desk.confirmation = null
        }
    }

    DeskWindowFrame {
        id: frame
        desk: desk
        hasBackdrop: glass.nativeBackdropActive
        width: desk.width - 2 * desk.motionRoom
        height: desk.height - 2 * desk.motionRoom
        transformOrigin: Item.TopLeft
        scale: desk.popScale
        x: desk.motionRoom + (1 - scale) * desk.scalePivot.x + desk.direction.x * desk.motionOffset
        y: desk.motionRoom + (1 - scale) * desk.scalePivot.y + desk.direction.y * desk.motionOffset

        // 页头右侧两个既有动作（从素材卡底部移入标题栏）
        DeskGlassButton {
            label: qsTr("导入本地音频")
            compact: true
            onActivated: importDialog.open()
        }
        DeskGlassButton {
            label: qsTr("移除素材")
            compact: true
            enabled: !!desk.activeMaterial.id && !desk.activeWriting
            onActivated: {
                desk.flush()
                const id = desk.activeMaterial.id
                desk.call("remove", {material_id:id}, function() {
                    desk.materials = desk.materials.filter(m => m.id !== id)
                    if (desk.activeMaterial.id === id) desk.selectMaterial(desk.materials[0] || {})
                })
            }
        }
    }

    // 主体：素材架 + 编辑器
    RowLayout {
        parent: frame.body
        anchors.fill: parent
        anchors.margins: 10
        spacing: 10

        // 左：素材暂存
        Rectangle {
            id: shelfCard
            Layout.preferredWidth: 250
            Layout.fillHeight: true
            color: Shell.theme.bg
            border.width: 1
            border.color: shellDrop.containsDrag ? Shell.theme.accent : Shell.theme.border
            radius: 10
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 10
                spacing: 8
                Item {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 22
                    Text {
                        anchors.left: parent.left
                        anchors.verticalCenter: parent.verticalCenter
                        text: qsTr("素材暂存")
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: 10
                        font.weight: Font.DemiBold
                    }
                    Text {
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        text: desk.materials.length
                        textFormat: Text.PlainText
                        color: Shell.theme.textDisabled
                        font.pixelSize: 9
                        font.family: "Cascadia Mono, Consolas"
                    }
                }
                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 56
                    radius: 9
                    color: Shell.theme.surfaceAlt
                    border.width: 1
                    border.color: Shell.theme.border
                    Text {
                        anchors.fill: parent
                        anchors.margins: 8
                        text: qsTr("将制作页的音轨或本地音频拖到这里")
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        color: Shell.theme.textSecondary
                        verticalAlignment: Text.AlignVCenter
                        horizontalAlignment: Text.AlignHCenter
                        font.pixelSize: 12
                    }
                }
                ListView {
                    id: shelf
                    objectName: "audioDeskShelf"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    spacing: 5
                    model: desk.materials
                    ScrollBar.vertical: VScrollBar { policy: ScrollBar.AsNeeded }
                    delegate: Rectangle {
                        id: card
                        required property var modelData
                        width: shelf.width
                        height: 40
                        radius: 8
                        color: desk.activeMaterial.id === modelData.id ? Shell.theme.tint : Shell.theme.surface
                        border.width: 1
                        border.color: desk.activeMaterial.id === modelData.id ? Shell.theme.accent : Shell.theme.border
                        Column {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.leftMargin: 8
                            anchors.rightMargin: 8
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2
                            Text {
                                width: parent.width
                                text: card.modelData.name
                                textFormat: Text.PlainText
                                elide: Text.ElideMiddle
                                color: Shell.theme.text
                                font.pixelSize: 11
                            }
                            Text {
                                width: parent.width
                                text: card.modelData.source && card.modelData.source.read_only ? qsTr("目录成品 · 只读") : card.modelData.source && card.modelData.source.item_id ? qsTr("项目音轨") : qsTr("本地文件")
                                textFormat: Text.PlainText
                                color: Shell.theme.textDisabled
                                font.pixelSize: 9
                            }
                        }
                        TapHandler { onTapped: desk.selectMaterial(card.modelData) }
                        DragHandler {
                            target: null
                            onActiveChanged: if (active) desk.dragMaterial(card.modelData)
                        }
                    }
                }
            }
            DropArea {
                id: shellDrop
                objectName: "audioDeskShelfDrop"
                anchors.fill: parent
                keys: ["application/x-vocalis-desk-track","text/uri-list"]
                onDropped: function(drop) {
                    if (drop.formats.indexOf("application/x-vocalis-desk-track") >= 0) {
                        const track = desk.api.takeDrop(drop.getDataAsString("application/x-vocalis-desk-track"),"track")
                        if (!track.item_id) { drop.accepted = false; return }
                        desk.call("add_track",track,function(data){ desk.receive(data.material) })
                    } else if (drop.hasUrls) {
                        for (const url of drop.urls) desk.addFile(url)
                    } else { drop.accepted = false; return }
                    drop.accept(Qt.CopyAction)
                }
            }
        }

        // 右：页签 → 白卡编辑器 → 状态行 → 底部动作条
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 8
            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                Rectangle {
                    id: waveTab
                    objectName: "audioDeskWaveTab"
                    Layout.preferredWidth: waveTabLabel.implicitWidth + 24
                    Layout.preferredHeight: 28
                    radius: 7
                    color: Shell.theme.surface
                    border.width: 1
                    border.color: desk.panel === 0 ? Shell.theme.borderStrong : Shell.theme.border
                    Text {
                        id: waveTabLabel
                        anchors.centerIn: parent
                        text: qsTr("波形精修")
                        textFormat: Text.PlainText
                        color: desk.panel === 0 ? Shell.theme.text : Shell.theme.textSecondary
                        font.pixelSize: 11
                        font.weight: desk.panel === 0 ? Font.Bold : Font.Normal
                    }
                    TapHandler { onTapped: desk.panel = 0 }
                }
                Rectangle {
                    id: speechTab
                    objectName: "audioDeskSpeechTab"
                    Layout.preferredWidth: speechTabLabel.implicitWidth + 24
                    Layout.preferredHeight: 28
                    radius: 7
                    color: Shell.theme.surface
                    border.width: 1
                    border.color: desk.panel === 1 ? Shell.theme.borderStrong : Shell.theme.border
                    Text {
                        id: speechTabLabel
                        anchors.centerIn: parent
                        text: qsTr("音频识别 / 翻译")
                        textFormat: Text.PlainText
                        color: desk.panel === 1 ? Shell.theme.text : Shell.theme.textSecondary
                        font.pixelSize: 11
                        font.weight: desk.panel === 1 ? Font.Bold : Font.Normal
                    }
                    TapHandler { onTapped: desk.panel = 1 }
                }
                Item { Layout.fillWidth: true }
            }
            Rectangle {
                id: editorCard
                // Only the material being written can be rebound by its reply.
                enabled: !desk.activeWriting
                Layout.fillWidth: true
                Layout.fillHeight: true
                radius: 10
                color: Shell.theme.bg
                border.width: 1
                border.color: Shell.theme.border
                StackLayout {
                    anchors.fill: parent
                    anchors.margins: 12
                    currentIndex: desk.panel
                    DeskWaveEditor {
                        id: wave
                        onDraftUpdated: function(key,state) { desk.remember(key,"editor_state",state) }
                    }
                    DeskSpeechPanel {
                        material: desk.activeMaterial
                        waveEditor: wave
                        speechState: desk.activeMaterial.speech_state || ({})
                        onTextEdited: function(state, apply) {
                            desk.remember(desk.activeMaterial.id, "speech_state", state)
                            if (apply) desk.flush()
                        }
                        onReplaceRequested: function(action) {
                            desk.ask(qsTr("重新翻译当前原文？"), qsTr("新结果将替换当前待用稿及手动修改。已应用的译文保留到下次应用。"), action)
                        }
                    }
                }
            }
            Text {
                Layout.fillWidth: true
                visible: desk.materialSummary.length > 0
                text: desk.materialSummary
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                elide: Text.ElideMiddle
                font.pixelSize: 11
                font.family: "Cascadia Mono, Consolas"
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                DeskGlassButton {
                    objectName: "audioDeskSaveAs"
                    Layout.preferredHeight: 30
                    label: qsTr("另存为新音频"); enabled: !!desk.activeMaterial.id && !desk.savingCopy && !desk.activeWriting
                    onActivated: desk.saveAsNew()
                }
                DeskGlassButton {
                    objectName: "audioDeskOverwrite"
                    Layout.preferredHeight: 30
                    emphasized: enabled
                    label: qsTr("替换原音轨")
                    enabled: !desk.activeWriting && !!(desk.activeMaterial.source && desk.activeMaterial.source.item_id && !desk.activeMaterial.source.read_only)
                    onActivated: desk.overwriteBound()
                }
                Item { Layout.fillWidth: true }
                Text {
                    text: desk.statusText.length > 0 ? desk.statusText : qsTr("就绪")
                    textFormat: Text.PlainText
                    color: Shell.theme.textDisabled
                    elide: Text.ElideMiddle
                    font.pixelSize: 11
                    font.family: "Cascadia Mono, Consolas"
                    Layout.maximumWidth: 260
                    HoverHandler { id: statusHover }
                    ToolTip.visible: truncated && statusHover.hovered
                    ToolTip.text: text
                }
            }
        }
    }
}
