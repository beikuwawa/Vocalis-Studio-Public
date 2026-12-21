pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Rectangle {
    id: diff
    required property var flowPage
    readonly property var flow: flowPage
    readonly property bool air: flow.category === "air"
    readonly property var categories: ({vws:"VWS", rwr:"RWR 人声", kill:"击杀音效", crew:"车组", radio:"无线电", unused:"旧音频"})
    readonly property var labels: ({matched:"已匹配", manual:"手动确认", missing:"缺失", review:"需确认", invalid:"已失效", pending:"待通过", runtime:"运行时决定", blocked:"无法构建", silence:"静音占位", made:"补做完成", optional:"可选", unused:"未使用"})
    property var sources: new Map()
    property var touched: new Set()
    property int unusedCount: 0
    ListModel { id: filtered }
    readonly property var options: ["all","missing","invalid","pending","review","matched","manual","silence","made","runtime","blocked","unused"]
    readonly property var groups: air ? ["all","vws","rwr","kill"] : ["all","crew","radio"]
    readonly property string filter: options[status.currentIndex]
    readonly property string group: groups[kind.currentIndex]
    readonly property bool small: width < 990
    readonly property string query: search.text.trim().toLowerCase()
    onFilterChanged: if (sources && sources.size) rebuild()
    onGroupChanged: if (sources && sources.size) rebuild()
    onQueryChanged: if (sources && sources.size) rebuild()
    readonly property var player: Shell.tools.patchPlayer
    border.color: Shell.theme.border
    color: Shell.theme.surface; radius: Shell.theme.radiusMd

    function include(row) {
        return (filter === "all" || flow.rowStatus(row) === filter)
            && (group === "all" || group === row.category)
            && (!query || [row.name, row.target, row.source, ...(row.candidates || [])].join(" ").toLowerCase().includes(query))
    }
    function rebuild() {
        filtered.clear()
        flow.rows.forEach((row, order) => { if (include(row)) filtered.append({order:order, row:row}) })
        sources.forEach(entry => {
            if (entry.unused && include(entry.row)) filtered.append({order:entry.order, row:entry.row})
        })
    }
    function resetInventory(files) {
        filtered.clear()
        unusedCount = 0
        sources.clear()
        touched.clear()
        // Keep the unused section after all targets, even if an optional slot is added.
        files.forEach((path,i) => {
            sources.set(path, {order:Number.MAX_SAFE_INTEGER - files.length + i, used:0, unused:false,
                row:{name:"—",category:"unused",source:path,status:"unused",target:"",reason:"尚未用于新版工程",candidates:[]}})
            touched.add(path)
        })
    }
    function use(path, delta) {
        const entry = sources.get(path)
        if (!entry) return
        entry.used += delta
        touched.add(path)
    }
    function references(row, delta) {
        if (row.source && !row.track_path) use(row.source, delta)
        if (row.status === "review") (row.candidates || []).forEach(path => use(path, delta))
    }
    function changeRow(pos, row, previous) {
        if (previous) references(previous, -1)
        references(row, 1)
        flow.projectRow(filtered, pos, row, include(row))
    }
    function finishChanges() {
        let count = unusedCount
        touched.forEach(path => {
            const entry = sources.get(path)
            if (entry.unused === !entry.used) return
            entry.unused = !entry.used
            count += entry.unused ? 1 : -1
            flow.projectRow(filtered, entry.order, entry.row, entry.unused && include(entry.row))
        })
        unusedCount = count
        touched.clear()
    }
    function listen(path) {
        if (!path) return
        if (player.currentItemId === path) player.toggle()
        else { player.load(path,path,0); player.play() }
    }
    function oldPath(relative) { return flow.projectData.audioDir + "/" + relative }
    function mapped() { map.close() }
    function choose(row, guide) {
        map.guided = guide
        map.unusedSource = row && row.status === "unused" ? row.source : ""
        const override = guide ? flow.rows.find(r=>r.id === "radar_lock") : row
        map.targets = guide || map.unusedSource
              ? flow.rows.filter(r=>!r.runtime_only && !r.build_blocked && (!guide || r.category==="rwr" || r.category==="kill"))
              : [row]
        if (air && (guide || map.unusedSource) && flow.summary.kill < 10)
            map.targets = map.targets.concat([{id:"+kill",name:"＋ 添加击杀音效",category:"kill",status:"optional",candidates:[]}])
        const pos = override ? map.targets.findIndex(r=>r.id===override.id) : -1
        target.currentIndex = Math.max(0,pos)
        map.chosen = map.compareOnly ? (map.item.source || "") : map.unusedSource
        mapSearch.clear()
        map.open()
    }
    onVisibleChanged: if (!visible) player.clear()
    component LabelText: Text {
        font.pixelSize: Shell.theme.fontBody; color: Shell.theme.text
        elide: Text.ElideRight; textFormat: Text.PlainText
    }
    component ValuePair: Column {
        property string primary
        property string secondary
        property string wiring: ""
        property string detail: ""
        spacing: 4
        LabelText { width: parent.width; text: parent.primary; font.weight: Font.DemiBold }
        LabelText { width: parent.width; text: parent.secondary; color: Shell.theme.textSecondary; font.pixelSize: 11; elide: Text.ElideMiddle }
        LabelText { width: parent.width; visible: !!text; text: parent.wiring; color: Shell.theme.textSecondary; font.pixelSize: 11 }
        HoverHandler { id: tip }
        ToolTip.visible: tip.hovered && !!secondary
        ToolTip.delay: 400
        ToolTip.text: primary + "\n" + secondary + (detail ? "\n" + detail : "")
    }
    ColumnLayout {
        anchors.fill: parent; anchors.margins: diff.small ? 14 : 22
        spacing: 12
        RowLayout {
            Layout.fillWidth: true
            LabelText { text: qsTr("核对差异"); font.pixelSize: 21; font.weight: Font.DemiBold }
            Item { Layout.fillWidth: true }
            FxButton {
                objectName: "patchGuide"; visible: diff.air
                label: diff.small ? "RWR / 击杀指引" : "RWR / 击杀音效指引"
                enabled: !diff.flow.busy; onActivated: diff.choose(null,true)
            }
            FxButton {
                objectName: "patchFill"; enabled: !diff.flow.busy && diff.flow.fillCount > 0
                label: qsTr("全部补 0.1 秒静音")
                onActivated: { fillPrompt.count = diff.flow.fillCount; fillPrompt.open() }
            }
        }
        LabelText {
            Layout.fillWidth: true
            text: "必需 " + diff.flow.summary.required
                + "    ·    已沿用 " + (diff.flow.summary.manual + diff.flow.summary.matched)
                + "    ·    需确认 " + diff.flow.reviewCount + "    ·    待制作 " + diff.flow.todoCount
                + "    ·    静音 " + diff.flow.silenceCount + "    ·    未使用 " + diff.unusedCount
                + (diff.air ? "    ·    可选击杀 " + diff.flow.summary.kill : "")
            color: Shell.theme.textSecondary
        }
        RowLayout {
            Layout.fillWidth: true; spacing: 10
            FxComboBox {
                id: status; implicitWidth: 170; label: model[currentIndex] || ""
                model: diff.options.map(k => k==="all" ? "全部状态  "+(diff.flow.rows.length + diff.unusedCount)
                         : diff.labels[k]+"  "+(k==="unused" ? diff.unusedCount : (diff.flow.summary.states[k]||0)))
                onActivated: n=> currentIndex=n
            }
            FxComboBox {
                id: kind; implicitWidth: 165; label: model[currentIndex] || ""
                model: diff.groups.map(k=>k==="all"?"全部类别":diff.categories[k]+"  "+(diff.flow.summary.kinds[k]||0))
                onActivated: n=>currentIndex=n
            }
            FxTextField { id: search; objectName: "patchDiffSearch"; Layout.fillWidth: true; placeholderText: qsTr("搜索目标或旧音频路径") }
        }
        Rectangle {
            id: grid
            Layout.fillWidth: true; Layout.fillHeight: true
            color: Shell.theme.surface; border.color: Shell.theme.border; radius: Shell.theme.radiusMd
            readonly property int actionW: diff.small ? 194 : 222
            readonly property int typeW: diff.small ? 68 : 100
            readonly property int stateW: diff.small ? 74 : 98
            readonly property real nameW: Math.max(58,(width-actionW-typeW-stateW-68)/2)
            Rectangle {
                x: 1; y: 1; width: parent.width-2; height: 34
                color: Shell.theme.surfaceAlt
                topLeftRadius: grid.radius; topRightRadius: grid.radius
                Row {
                    x: 14; anchors.verticalCenter: parent.verticalCenter; spacing: 10
                    Repeater {
                        model: ["新版目标","旧音频 / 对应来源","类别","状态","操作"]
                        LabelText {
                            required property int index
                            required property string modelData
                            width: [grid.nameW,grid.nameW,grid.typeW,grid.stateW,grid.actionW][index]
                            text: modelData; font.pixelSize: 11; font.weight: Font.DemiBold; color: Shell.theme.textSecondary
                        }
                    }
                }
            }
            ListView {
                id: table
                x: 1; y: 35; width: parent.width-2; height: Math.max(0,parent.height-36)
                clip: true; reuseItems: true; boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: VScrollBar {}
                model: filtered
                delegate: Item {
                    id: item
                    required property var row
                    width: table.width; height: 64
                    readonly property var r: row
                    readonly property string status: diff.flow.rowStatus(r)
                    readonly property bool compareOnly: !!r.track_path || !!r.track_error
                    readonly property bool retry: !!r.todo && !!r.can_pass && !r.track_path
                    readonly property string src: r.source || (r.candidates || [])[0] || ""
                    readonly property string path: r.track_path || r.silence_path || (r.source ? diff.oldPath(r.source) : "")
                    Rectangle { width: parent.width; height: 1; color: Shell.theme.border }
                    RowLayout {
                        x: 13; height: parent.height; spacing: 10
                        ValuePair { Layout.preferredWidth: grid.nameW; primary: item.r.name; secondary: item.r.target || item.r.reason }
                        ValuePair {
                            Layout.preferredWidth: grid.nameW
                            primary: (item.r.candidates || []).length>1 && !item.r.source ? item.r.candidates.length+" 个候选"
                                   : item.src ? item.src.split("/").pop() : item.r.track_path ? "当前音轨" : item.r.silence_path ? "0.1 秒" : "—"
                            secondary: item.src || item.r.track_path || item.r.silence_path || item.r.reason
                            wiring: item.r.category !== "vws" ? "" : !(item.r.event_ids || []).length ? qsTr("未找到静态接线")
                                  : (item.r.unwired_assets || []).length ? qsTr("已接线 · 部分未找到静态接线") : qsTr("已接线")
                            detail: (item.r.unwired_assets || []).length ? qsTr("未找到静态接线，游戏内播放未确认") + "\n" + item.r.unwired_assets.join("\n") : ""
                        }
                        LabelText { Layout.preferredWidth: grid.typeW; text: diff.categories[item.r.category]; color: Shell.theme.textSecondary }
                        LabelText {
                            Layout.preferredWidth: grid.stateW; text: diff.labels[item.status] || item.status
                            font.weight: Font.DemiBold
                            color: ["review","pending"].includes(item.status) ? Shell.theme.accentText
                                 : ["invalid","missing","blocked"].includes(item.status) ? Shell.theme.danger
                                 : item.r.passed ? Shell.theme.success : Shell.theme.textSecondary
                            HoverHandler { id: stateHover }
                            ToolTip.visible: stateHover.hovered && !!item.r.reason; ToolTip.text: item.r.reason
                        }
                        Row {
                            Layout.preferredWidth: grid.actionW; spacing: 5
                            FxButton {
                                compact: true; visible: !!item.path
                                label: diff.player.playing && diff.player.currentItemId === item.path ? "暂停" : "试听"
                                onActivated: diff.listen(item.path)
                            }
                            FxButton {
                                visible: !item.r.runtime_only && !item.r.build_blocked; compact: true
                                objectName: "patchMap_" + (item.r.id || "")
                                label: item.compareOnly ? (diff.small ? "比对" : "比对原音") : (diff.small ? "对应" : "手动对应")
                                enabled: !diff.flow.busy
                                onActivated: diff.choose(item.r,false)
                            }
                            FxButton {
                                visible: item.retry || (!!item.r.id && item.r.category !== "kill" && (!!item.r.passed || !!item.r.invalid))
                                objectName: (item.retry ? "patchRetry_" : item.r.invalid ? "patchUndo_" : "patchInvalidate_") + (item.r.id || "")
                                label: item.retry ? qsTr("重试写入") : item.r.invalid ? qsTr("撤销失效") : qsTr("标记失效")
                                compact: true; enabled: !diff.flow.busy
                                onActivated: {
                                    if (item.retry) diff.flow.request("pass", {slot:item.r.id, revision:item.r.revision || ""})
                                    else diff.flow.request(item.r.invalid ? "undo" : "invalidate", {slot:item.r.id})
                                }
                            }
                        }
                    }
                }
                LabelText { anchors.centerIn: parent; visible: table.count===0; text: qsTr("没有符合条件的条目"); color: Shell.theme.textSecondary }
            }
        }
        LabelText { visible: !!diff.player.lastErrorCode; Layout.fillWidth: true; color: Shell.theme.danger; text: diff.player.lastErrorDetail || diff.player.lastErrorCode }
    }

    FxDialog {
        id: fillPrompt
        property int count
        parent: Overlay.overlay; title: qsTr("补齐待制作的音频")
        description: qsTr("为 %1 个缺失或已标记失效的必需目标写入 0.1 秒静音。已通过、需确认、待通过和可选击杀均保持不变。").arg(count)
        actions: [
            FxButton { label: qsTr("取消"); onActivated: fillPrompt.close() },
            PrimaryButton { label: qsTr("确认补齐"); objectName: "patchFillConfirm"; onActivated: { fillPrompt.close(); diff.flow.request("silence",{count:fillPrompt.count}) } }
        ]
    }
    FxDialog {
        id: map
        objectName: "patchMapping"
        parent: Overlay.overlay
        implicitWidth: 730
        property bool guided
        property string chosen
        property string unusedSource
        property var targets: []
        readonly property var item: targets[target.currentIndex] || ({id:"",candidates:[]})
        readonly property bool compareOnly: !!item.track_path || !!item.track_error
        readonly property bool replacing: !!item.passed || !!item.invalid || ["matched","manual","silence"].includes(item.status)
        readonly property var paths: {
            const searchText = mapSearch.text.toLowerCase().trim()
            const first = new Set(item.candidates || [])
            if (item.source) first.add(item.source)
            if (unusedSource) first.add(unusedSource)
            return [...first, ...(diff.flow.projectData.files || []).filter(p=>!first.has(p))].filter(p=>p.toLowerCase().includes(searchText))
        }
        title: compareOnly ? qsTr("比对原音") : guided ? qsTr("RWR / 击杀音效指引") : qsTr("手动对应")
        description: compareOnly ? qsTr("本条已有制作音轨，可在这里对比旧音频。如需更换，请先标记失效，再到制作台导入。")
                                 : guided ? qsTr("RWR 请选择人声，循环与蜂鸣器在校对打包中设置。击杀音效可选，最多 10 条。自定义文件名可直接对应，无需改名。")
                           : item.reason || qsTr("选择旧目录中的音频与新版目标对应，旧文件将保留原名。")
        onClosed: diff.player.clear()
        closePolicy: diff.flow.busy ? Popup.NoAutoClose : Popup.CloseOnEscape
        function save() {
            if (compareOnly) return
            diff.flow.request("map",{slot:item.id, source:chosen, confirmed:replacing})
        }
        RowLayout {
            Layout.fillWidth: true
            LabelText { Layout.fillWidth: true; text: qsTr("新版目标"); font.weight: Font.DemiBold }
            FxButton {
                objectName: "patchCompareTrack"
                visible: !!map.item.track_path
                compact: true
                label: diff.player.playing && diff.player.currentItemId === map.item.track_path
                       ? qsTr("暂停音轨") : qsTr("试听当前音轨")
                onActivated: diff.listen(map.item.track_path)
            }
        }
        FxComboBox {
            id: target; Layout.fillWidth: true; objectName: "patchMapTarget"
            label: model[currentIndex] || ""
            model: map.targets.map(r=>diff.categories[r.category]+"   ·   "+r.name+"    "+ (diff.labels[r.status] || ""))
            elideOptions: true
            onActivated: n=>{ currentIndex=n; map.chosen = map.compareOnly ? (map.item.source || "") : map.unusedSource }
        }
        LabelText {
            Layout.fillWidth: true
            text: map.item.target || qsTr("独立 Audio 1  ·  随机播放一条击杀音效")
            color: Shell.theme.textSecondary
            ToolTip.visible: targetHover.hovered; ToolTip.text: text
            HoverHandler { id: targetHover }
        }
        FxTextField { id: mapSearch; objectName: "patchMapSearch"; Layout.fillWidth: true; placeholderText: qsTr("搜索旧文件名或相对路径") }
        ListView {
            id: candidates
            Layout.fillWidth: true; Layout.preferredHeight: Math.min(248,Math.max(72,map.parent.height-455))
            clip: true; reuseItems: true; model: map.paths
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: VScrollBar {}
            delegate: AbstractButton {
                id: candidate
                required property string modelData
                required property int index
                objectName: "patchCandidate"+index
                width: candidates.width; height: 46; hoverEnabled: true
                background: Rectangle {
                    radius: 6; color: candidate.modelData === map.chosen ? Shell.theme.tint : candidate.hovered ? Shell.theme.hover : Shell.theme.surface
                    Rectangle { anchors.bottom: parent.bottom; height: 1; width: parent.width; color: Shell.theme.border }
                }
                onClicked: map.chosen = modelData
                LabelText {
                    x: 12; width: parent.width - 94; anchors.verticalCenter: parent.verticalCenter
                    text: candidate.modelData; elide: Text.ElideMiddle
                    color: candidate.modelData === map.chosen ? Shell.theme.accentText : Shell.theme.text
                    ToolTip.visible: truncated && candidate.hovered; ToolTip.text: text
                }
                FxButton {
                    anchors.verticalCenter: parent.verticalCenter; anchors.right: parent.right; anchors.rightMargin: 14
                    label: diff.player.playing && diff.player.currentItemId === diff.oldPath(candidate.modelData) ? "暂停" : "试听"
                    compact: true; onActivated: diff.listen(diff.oldPath(candidate.modelData))
                }
            }
            LabelText { visible: !candidates.count; anchors.centerIn: parent; text: qsTr("没有匹配的音频") }
        }
        LabelText {
            Layout.fillWidth: true; color: diff.flow.owner.problem ? Shell.theme.danger : Shell.theme.textSecondary
            text: diff.flow.owner.problem || (map.chosen ? "已选  "+map.chosen : "请选择一条旧音频")
            elide: Text.ElideMiddle
        }
        actions: [
            FxButton { objectName:"patchMapCancel"; label: map.compareOnly ? "关闭" : "取消"; enabled: !diff.flow.busy; onActivated: map.close() },
            PrimaryButton {
                objectName: "patchMapAccept"
                visible: !map.compareOnly
                label: map.replacing ? "替换对应…" : "确认对应"
                enabled: !diff.flow.busy && !!map.chosen && !!map.item.id && !map.item.track_path && !map.item.track_error
                onActivated: map.replacing ? replace.open() : map.save()
            }
        ]
    }
    FxDialog {
        id: replace; parent: Overlay.overlay; title: qsTr("替换已有对应？")
        description: (map.item.name || "") + "\n" + (map.item.source || "静音占位") + "  →  " + map.chosen
        actions: [
            FxButton { label: "取消"; onActivated: replace.close() },
            PrimaryButton { label: "确定替换"; onActivated: { replace.close(); map.save() } }
        ]
    }
}
