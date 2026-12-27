pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import Vocalis 1.0

Item {
    id: flow
    objectName: "patchWorkflow"
    required property var owner
    required property var initial
    property var projectData: initial || ({})
    property var rows: []
    property var positions: ({})
    ListModel { id: pendingRows }
    property int stage: projectData.stage || 1
    property int reached: projectData.reached || stage
    property string selectedId
    property string message
    property string warning: initial.warning || ""
    property bool attached: false
    property bool haveDesk: false
    property var pendingSlots: []
    property var delivery: initial.delivery || ({})
    readonly property bool deliveryReady: !!delivery.directory && attached
                                           && delivery.work_id === projectData.work_id
                                           && Shell.client.openedProjectId === projectData.work_id
    readonly property bool indexed: !!projectData.work_id
    readonly property bool busy: owner.busy
    readonly property string category: projectData.category || "air"
    readonly property string language: projectData.language || "jp"
    property var summary: emptySummary()
    readonly property int silenceCount: summary.silence
    readonly property int missingCount: summary.missing
    readonly property int reviewCount: summary.review + summary.blocked
    readonly property int fillCount: summary.fill
    readonly property int todoCount: pendingRows.count
    readonly property var stages: [qsTr("选择音频"), qsTr("核对差异"), qsTr("补齐音频"), qsTr("校对与打包")]
    readonly property bool pendingSource: !indexed ? !!source.text || engine.edited || !!roster.text
                  : source.text.trim() !== projectData.audioDir || engine.text.trim() !== projectData.fspro
    readonly property string runningText: owner.savingIndex ? qsTr("正在保存核对结果…") : ({"index":"正在读取音频目录和工程目标…","attach":"正在打开制作项目…",
        "silence":"正在写入静音占位…","publish":"正在另存本次成品…","map":"正在保存对应…",
        "invalidate":"正在撤销成品资格…","undo":"正在恢复成品…","pass":"正在写入成品…",
        "adopt":"正在将静音放入音轨…","refresh":"正在读取当前音轨…","stage":"正在保存步骤…"})[owner.operation] || ""

    function emptySummary() {
        return {matched:0, manual:0, made:0, silence:0, missing:0, review:0, invalid:0,
                fill:0, kill:0, required:0, blocked:0, runtime:0, kinds:{}, states:{}}
    }
    function rowStatus(row) {
        if (row.runtime_only) return "runtime"
        if (row.build_blocked) return "blocked"
        if (row.todo && row.can_pass) return "pending"
        return row.invalid ? "invalid" : row.status
    }
    function countRow(counts, row, change) {
        const status = rowStatus(row)
        counts.kinds[row.category] = (counts.kinds[row.category] || 0) + change
        counts.states[status] = (counts.states[status] || 0) + change
        if (row.runtime_only) { counts.runtime += change; return }
        if (row.build_blocked) { counts.blocked += change; return }
        if (row.category === "kill") {
            if (row.passed) counts.kill += change
            return
        }
        counts.required += change
        if (row.silence_eligible) counts.fill += change
        if (row.todo) {
            if (row.invalid) counts.invalid += change
            else if (row.status === "missing") counts.missing += change
        } else if (row.passed) counts[row.status] += change
        else if (row.status === "review") counts.review += change
    }

    // Both views keep stable, ordered projections. An acknowledgement only
    // inserts, replaces or removes the affected rows, preserving scroll position.
    function positionFor(model, order) {
        let lo = 0, hi = model.count
        while (lo < hi) {
            const mid = Math.floor((lo + hi) / 2)
            if (model.get(mid).order < order) lo = mid + 1
            else hi = mid
        }
        return lo
    }
    function projectRow(model, order, row, include) {
        if (!model.count || model.get(model.count - 1).order < order) {
            if (include) model.append({order:order, row:row})
            return
        }
        const index = positionFor(model, order)
        if (index < model.count && model.get(index).order === order) {
            if (include) model.set(index, {row:row})
            else model.remove(index)
        } else if (include) model.insert(index, {order:order, row:row})
    }
    function applyRows(batch, reset) {
        const counts = reset ? emptySummary() : Object.assign({},summary)
        if (reset) {
            rows = []
            positions = Object.create(null)
            pendingRows.clear()
            diff.resetInventory(projectData.files || [])
        }
        for (const row of batch) {
            const id = row.id
            if (positions[id] === undefined) positions[id] = rows.length
            const pos = positions[id]
            const previous = rows[pos]
            if (previous) countRow(counts, previous, -1)
            rows[pos] = row
            countRow(counts, row, 1)
            if (row.todo || (previous && previous.todo))
                projectRow(pendingRows, pos, row, !!row.todo && !row.runtime_only && !row.build_blocked && row.category !== "kill")
            diff.changeRow(pos, row, previous)
        }
        diff.finishChanges()
        summary = counts
    }
    function request(op, payload) {
        if (op !== "attach" && op !== "refresh") warning = ""
        owner.request(op, payload || {})
    }
    function confirmLeave() {
        if (pendingSource || (desk.item && desk.item.hasDraft)) {
            discard.open()
            return true
        }
        return false
    }
    function check() {
        if (!source.text.trim() || !engine.text.trim()) {
            owner.problem = qsTr("请选择旧音频目录和新版 FMOD 工程。")
            return
        }
        request("index", {audioDir:source.text,fspro:engine.text,category:kind.currentIndex ? "land" : "air",
            language:lang.codes[lang.currentIndex],speakers:roster.text.split(/[，,、]/),
            groups:[["crew","radio"],["crew"],["radio"]][scope.currentIndex]})
    }
    function applyStep() {
        reached = Math.max(reached,stage)
        if (stage !== 3) Shell.tools.patchPlayer.clear()
        if ((stage === 3 || stage === 4) && !attached) request("attach")
        else if (stage === 3) haveDesk = true
    }
    function go(n) {
        if (busy || !indexed) return
        if (stage === 1 && pendingSource) {
            owner.problem = qsTr("路径已更改，请重新核对或恢复已保存的路径。")
            return
        }
        message = ""
        request("stage",{stage:n})
    }
    function requestFailed(op) {
        if (op === "attach") stage = 2
    }
    function updateTrack(slot) {
        if (!slot) return
        if (busy) {
            if (!pendingSlots.includes(slot)) pendingSlots.push(slot)
            return
        }
        request("refresh", {slot:slot})
    }
    function accept(op,r) {
        if (op === "index") {
            projectData = r
            applyRows(r.rows, true)
            stage = 2
            reached = 2
            source.text = r.audioDir
            engine.text = r.fspro
            message = qsTr("核对完成，已保存本次索引。")
            delivery = r.delivery || ({})
        } else if (op === "attach") {
            Shell.client.adoptPatchProject(r.opened)
            attached = true
            if (stage === 3) haveDesk = true
        } else if (op === "stage") {
            stage = r.stage
            applyStep()
        } else if (op === "publish") {
            delivery = r
            if (Shell.audioSettings.loaded && !Shell.audioSettings.dirty) Shell.audioSettings.reload()
            message = r.message || qsTr("成品已另存，可进入校对与打包。")
        } else if (r.changed) {
            if (r.changed.length) {
                applyRows(r.changed, false)
                delivery = ({})
            }
            if (op === "invalidate") message = qsTr("已标记失效，可在补齐音频中重做，或在此撤销。")
            if (op === "undo") message = qsTr("已撤销失效标记。")
            if (op === "pass") message = qsTr("已通过，成品已写入。")
            if (op === "map") { diff.mapped(); message = qsTr("已保存对应关系。") }
            if (op === "silence") message = qsTr("已补入 %1 条静音。").arg(r.changed.length)
            if (op === "adopt" && desk.item) desk.item.reloadTrack()
        }
        if (r.warning) {
            message = ""
            warning = r.warning
        }
        if (pendingSlots.length && !busy) updateTrack(pendingSlots.shift())
    }
    Component.onCompleted: {
        if (indexed) {
            applyRows(projectData.rows || [], true)
            applyStep()
        }
    }

    component Title: Text {
        color: Shell.theme.text
        font.pixelSize: 18; font.weight: Font.DemiBold
        textFormat: Text.PlainText
    }
    component Caption: Text {
        color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontBody
        wrapMode: Text.Wrap; textFormat: Text.PlainText
    }
    component Box: Rectangle {
        radius: Shell.theme.radiusMd; color: Shell.theme.surface; border.color: Shell.theme.border
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 10
        Box {
            Layout.fillWidth: true; implicitHeight: flow.width < 900 ? 100 : 62
            RowLayout {
                id: heading
                anchors.left: parent.left; anchors.leftMargin: 18
                anchors.top: parent.top; height: 58
                width: flow.width < 900 ? parent.width - 36 : Math.max(195, parent.width - 698)
                spacing: 14
                FxButton { objectName: "patchBack"; label: qsTr("← 项目"); compact: true; enabled: !flow.busy; onActivated: flow.owner.leaveProject() }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 1
                    Text { text: qsTr("语音包更新"); font.pixelSize: 11; color: Shell.theme.accentText }
                    Title { Layout.fillWidth: true; text: flow.projectData.name || ""; elide: Text.ElideRight }
                }
            }
            RowLayout {
                x: flow.width < 900 ? 16 : heading.x + heading.width + 8
                width: parent.width - x - 16
                y: flow.width < 900 ? 53 : 11; height: 40; spacing: 4
                Repeater {
                    model: flow.stages
                    delegate: AbstractButton {
                        id: step
                        required property string modelData
                        required property int index
                        objectName: "patchStage"+(index+1)
                        Layout.fillWidth: true; Layout.preferredWidth: 140; Layout.fillHeight: true
                        enabled: index < flow.reached && flow.stage !== index + 1 && !flow.busy
                        hoverEnabled: true
                        onClicked: flow.go(index+1)
                        background: Rectangle {
                            color: flow.stage === step.index+1 ? Shell.theme.tint : step.hovered ? Shell.theme.hover : "transparent"
                            radius: Shell.theme.radiusMd
                        }
                        contentItem: Text {
                            text: "0" + (step.index+1) + "  " + step.modelData
                            color: flow.stage === step.index+1 ? Shell.theme.accentText : step.index < flow.reached ? Shell.theme.text : Shell.theme.textDisabled
                            horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                            font.weight: Font.DemiBold; font.pixelSize: flow.width < 620 ? 11 : 13
                        }
                    }
                }
            }
        }
        Item {
            Layout.fillHeight: true; Layout.fillWidth: true
            visible: flow.stage !== 3
            Box {
                anchors.fill: parent
                visible: flow.stage === 1 || flow.stage === 4
            }
            Flickable {
                visible: flow.stage === 1
                anchors.fill: parent; clip: true; contentWidth: width
                contentHeight: form.implicitHeight + 64; boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: VScrollBar {}
                ColumnLayout {
                    id: form
                    x: 32; y: 28; width: parent.width-64
                    spacing: 14
                    Title { text: qsTr("选择音频与目标工程"); font.pixelSize: 23 }
                    Caption { Layout.fillWidth: true; text: qsTr("只读取旧目录下的音频和新版工程的可替换目标。无需旧 Bank 或旧工程。") }
                    Item { implicitHeight: 3 }
                    Title { text: qsTr("旧语音包的音频目录"); font.pixelSize: 14 }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 10
                        FxTextField { id: source; objectName: "patchSource"; Layout.fillWidth: true; text: flow.projectData.audioDir || ""; placeholderText: qsTr("粘贴文件夹路径，支持嵌套目录"); selectByMouse: true }
                        FxButton { label: qsTr("选择目录…"); onActivated: folder.open() }
                    }
                    Title { text: qsTr("新版 FMOD 工程文件"); font.pixelSize: 14 }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 10
                        FxTextField {
                            id: engine; objectName: "patchFspro"; Layout.fillWidth: true
                            property bool edited: false
                            Binding on text {
                                when: !engine.edited && !flow.indexed
                                value: Shell.settings.defaultFmodProject
                                restoreMode: Binding.RestoreNone
                            }
                            Component.onCompleted: if (flow.indexed) text = flow.projectData.fspro
                            onTextEdited: edited = true
                            placeholderText: qsTr("粘贴 .fspro 文件路径"); selectByMouse: true
                        }
                        FxButton { label: qsTr("选择工程…"); onActivated: file.open() }
                    }
                    GridLayout {
                        Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 10
                        columns: flow.width < 810 ? 2 : kind.currentIndex ? 4 : 3
                        enabled: !flow.indexed
                        ColumnLayout {
                            Layout.fillWidth: true
                            Title { text: qsTr("制作类型"); font.pixelSize: 14 }
                            FxComboBox {
                                id: kind; Layout.fillWidth: true; implicitWidth: 120; label: model[currentIndex]
                                model: ["空战","陆战"]; currentIndex: flow.category === "land" ? 1 : 0
                                onActivated: i => {
                                    if (i === 1 && lang.codes[lang.currentIndex] === "ru") lang.currentIndex = 0
                                    currentIndex = i
                                }
                            }
                        }
                        ColumnLayout {
                            visible: !!kind.currentIndex
                            Layout.fillWidth: true
                            Title { text: qsTr("陆战范围"); font.pixelSize: 14 }
                            FxComboBox {
                                id: scope; Layout.fillWidth: true; implicitWidth: 164
                                model: ["车组与无线电","仅车组","仅无线电"]
                                label: model[currentIndex]
                                currentIndex: !flow.projectData.groups || flow.projectData.groups.length !== 1 ? 0 : flow.projectData.groups[0] === "crew" ? 1 : 2
                                onActivated: i=> currentIndex=i
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            Title { text: qsTr("制作语种"); font.pixelSize: 14 }
                            FxComboBox {
                                id: lang
                                Layout.fillWidth: true
                                implicitWidth: currentIndex === 3 ? 164 : 112
                                readonly property var codes: kind.currentIndex === 0 ? ["zh","jp","en","ru"] : ["zh","jp","en"]
                                model: codes.map(code => I18n.text("air.language." + code))
                                label: model[currentIndex] || ""
                                currentIndex: codes.indexOf(flow.language)
                                onActivated: i => currentIndex = i
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            Title { text: qsTr("说话人（可选）"); font.pixelSize: 14 }
                            FxTextField { id: roster; objectName: "patchSpeakers"; Layout.fillWidth: true; placeholderText: qsTr("多位用逗号分隔"); text: flow.projectData.speakers ? flow.projectData.speakers.join("，") : "" }
                        }
                    }
                    Caption { Layout.fillWidth: true; text: flow.indexed ? qsTr("返回其他步骤沿用已有索引。更换目录或工程后，请重新核对。") : qsTr("核对后固定制作范围、语种和说话人。留空将创建一位默认说话人，可稍后配置模型。") }
                }
            }
            PatchDiff { id: diff; objectName: "patchDiff"; anchors.fill: parent; visible: flow.stage === 2; flowPage: flow }
            Flickable {
                objectName: "patchAudit"; visible: flow.stage === 4
                anchors.fill: parent; clip: true; contentWidth: width; contentHeight: audit.implicitHeight + 56
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: VScrollBar {}
                ColumnLayout {
                    id: audit
                    x: 28; y: 26; width: parent.width - 56; spacing: 14
                    Title { text: qsTr("本次成品"); font.pixelSize: 23 }
                    Caption {
                        Layout.fillWidth: true
                        text: (flow.category === "air" ? "空战  ·  VWS / RWR" : ("陆战  ·  " + (flow.projectData.groups || []).map(g=>g==="crew"?"车组":"无线电").join(" / ")))
                            + (flow.category==="air" ? "  ·  可选击杀 " + flow.summary.kill : "")
                    }
                    GridLayout {
                        columns: flow.width > 780 ? 5 : 3
                        Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 10
                        Repeater {
                            model: [["沿用",flow.summary.matched+flow.summary.manual],["补做完成",flow.summary.made],
                                    ["静音占位",flow.silenceCount],["待制作",flow.todoCount],["需确认",flow.reviewCount]]
                            Rectangle {
                                required property var modelData
                                required property int index
                                Layout.fillWidth: true; Layout.preferredWidth: 145; implicitHeight: 96
                                radius: Shell.theme.radiusMd; color: index >= 3 && modelData[1] ? Shell.theme.tint : Shell.theme.surfaceAlt
                                Column {
                                    x: 18; y: 15; spacing: 4
                                    Caption { text: modelData[0] }
                                    Title { text: modelData[1]; font.pixelSize: 28; color: index >= 3 && modelData[1] ? Shell.theme.accentText : Shell.theme.text }
                                }
                            }
                        }
                    }
                    Title { text: qsTr("新版工程"); font.pixelSize: 14 }
                    Caption { Layout.fillWidth: true; text: flow.projectData.fspro || ""; wrapMode: Text.WrapAnywhere }
                    Caption {
                        Layout.fillWidth: true
                        color: flow.reviewCount || flow.todoCount ? Shell.theme.accentText : Shell.theme.text
                        text: flow.summary.blocked
                            ? qsTr("当前工程有 %1 个目标暂不支持构建，请在核对差异中查看原因。").arg(flow.summary.blocked)
                            : flow.reviewCount || flow.todoCount
                            ? qsTr("还有 %1 项需要处理。请确认对应，或补齐音频后点击通过。").arg(flow.reviewCount + flow.todoCount)
                            : qsTr("另存到本项目独立成品目录，兼容音频原样复制。格式不符时按项目规格转换，不更改旧目录。")
                    }
                    Caption {
                        Layout.fillWidth: true; visible: !!text; wrapMode: Text.WrapAnywhere
                        text: !flow.delivery.directory ? ""
                            : flow.delivery.copied === undefined ? qsTr("已另存成品  ") + flow.delivery.directory
                            : qsTr("本次成品  ") + flow.delivery.directory
                                 + "\n已复制 " + flow.delivery.copied + "   ·   已适配 " + flow.delivery.converted + "   ·   静音 " + flow.delivery.silence
                                 + (flow.delivery.converted ? "\n" + flow.delivery.converted_names.join("、") : "")
                    }
                    Caption {
                        Layout.fillWidth: true
                        text: flow.delivery.directory ? qsTr("可查看产物审计或进入 FMOD 构建页，构建前仍需核对成品和映射。")
                            : flow.projectData.publication ? qsTr("上次成品已不适用于当前目录、工程或音轨，请重新另存。")
                            : qsTr("另存后可查看产物审计或直接进入 FMOD 构建页。")
                    }
                    FxButton { label: qsTr("返回核对差异"); onActivated: flow.go(2) }
                }
            }
        }
        Loader {
            id: desk
            visible: flow.stage === 3
            active: flow.haveDesk
            Layout.fillHeight: true; Layout.fillWidth: true; Layout.minimumHeight: 0
            onLoaded: if (flow.selectedId) item.currentId = flow.selectedId
            sourceComponent: PatchDesk {
                flowPage: flow; shownRows: pendingRows; category: flow.category; language: flow.language
                audioDir: flow.projectData.audioDir || ""
                modelEditor: flow.owner.modelEditor
                onTrackChanged: key => flow.updateTrack(key)
                onAdoptSilence: (key,speaker) => flow.request("adopt", {slot:key,speaker:speaker})
                onCurrentIdChanged: if (currentId) flow.selectedId = currentId
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            FxButton {
                objectName: "patchPrevious"
                visible: flow.stage > 1; label: qsTr("上一步"); enabled: !flow.busy
                onActivated: flow.go(flow.stage-1)
            }
            Caption {
                Layout.fillWidth: true; maximumLineCount: 2; elide: Text.ElideRight
                color: flow.owner.problem || flow.warning ? Shell.theme.danger : Shell.theme.textSecondary
                text: flow.runningText || flow.owner.problem || flow.warning || (flow.stage===4 ? Shell.workspaceError : "") || flow.message ||
                    (flow.stage === 2 ? qsTr("手动对应与静音确认后即保存。") : flow.stage === 3 ? qsTr("待制作音轨通过后才写入成品目录。") : "")
                ToolTip.text: text; ToolTip.visible: truncated && reasonHover.hovered
                HoverHandler { id: reasonHover }
            }
            FxButton {
                visible: flow.busy && flow.owner.operation === "index" && !flow.owner.savingIndex
                label: qsTr("取消读取")
                onActivated: Shell.tools.patchRequest("cancel",{})
            }
            FxButton {
                visible: flow.stage === 1 && flow.indexed && flow.pendingSource
                enabled: !flow.busy; label: qsTr("恢复已保存路径")
                onActivated: {
                    source.text = flow.projectData.audioDir
                    engine.text = flow.projectData.fspro
                    flow.owner.problem = ""
                }
            }
            FxButton {
                visible: flow.stage === 1 && flow.indexed && !flow.pendingSource
                enabled: !flow.busy; label: qsTr("沿用已有索引"); onActivated: flow.go(2)
            }
            PrimaryButton {
                visible: flow.stage === 1
                enabled: !flow.busy
                objectName: "patchIndex"; label: flow.indexed ? qsTr("重新核对") : qsTr("核对差异  →")
                onActivated: flow.check()
            }
            PrimaryButton {
                visible: flow.stage === 2 || flow.stage === 3
                objectName: "patchNext"
                enabled: !flow.busy
                label: flow.stage === 2 ? qsTr("进入制作台  →") : qsTr("校对与打包  →")
                onActivated: flow.go(flow.stage+1)
            }
            FxButton {
                objectName: "patchProductAudit"
                visible: flow.stage === 4 && flow.deliveryReady
                label: qsTr("产物审计")
                enabled: !flow.busy && !Shell.pack.busy
                onActivated: Shell.setPage(9)
            }
            PrimaryButton {
                visible: flow.stage === 4; objectName: "patchPublish"
                enabled: !flow.busy && !Shell.pack.busy && flow.attached
                         && (flow.deliveryReady || (!flow.todoCount && !flow.reviewCount))
                label: flow.deliveryReady ? qsTr("进入校对打包  →") : qsTr("另存本次成品")
                onActivated: {
                    if (flow.deliveryReady) Shell.setPage(11)
                    else flow.request("publish")
                }
            }
        }
    }
    FolderDialog { id: folder; onAccepted: source.text = Shell.tools.patchLocalPath(selectedFolder) }
    FileDialog {
        id: file; nameFilters: ["FMOD Studio (*.fspro)"]
        onAccepted: {
            engine.edited = true
            engine.text = Shell.tools.patchLocalPath(selectedFile)
        }
    }
    FxDialog {
        id: discard; parent: Overlay.overlay
        title: qsTr("返回项目列表？")
        description: qsTr("尚未提交的输入将丢弃。已确认的映射、静音和音轨会保留。")
        actions: [
            FxButton { label: qsTr("继续编辑"); onActivated: discard.close() },
            PrimaryButton { label: qsTr("放弃未提交输入"); onActivated: { discard.close(); flow.owner.finishLeave() } }
        ]
    }
}
