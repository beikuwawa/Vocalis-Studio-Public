// ProjectWorkspaceWindow / ProjectOverview 的 QML 呈现。
// 仅消费现有只读项目投影；打开、封面与移除沿用 ServiceClient，不初始化模型或台词。
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Window
import QtQuick.Dialogs
import Vocalis 1.0

Item {
    id: workspace
    objectName: "projectWorkspacePage"
    property real landingArrival: 1
    readonly property real recentReveal: Math.max(0, Math.min(1, (landingArrival - 0.15) / 0.85))
    readonly property bool voiceProjectsVisible: toolsLanding.visible && !!toolsLanding.item && toolsLanding.item.activeIndex === 0
    // 项目列表页是跨工作流的统一表（含工具项目）：看列表时监视全部可见行，工具枢纽/概览仍按当前工作流过
    readonly property bool listVisible: !toolsWorkflow && !overviewVisible
    readonly property bool completionVisible: visible && (listVisible || voiceProjectsVisible || overviewVisible) && Window.window !== null && Window.window.visible
    function refreshCompletionWatch() {
        const workflow = listVisible ? "" : Shell.workspaceWorkflow
        if (completionVisible) {
            if (overviewVisible) Shell.client.watchRecentCompletion("workspace-overview", 1, workflow)
            else Shell.client.watchRecentCompletion("workspace-recent", 12, workflow)
        } else {
            Shell.client.stopRecentCompletion("workspace-recent")
            Shell.client.stopRecentCompletion("workspace-overview")
        }
    }
    onCompletionVisibleChanged: refreshCompletionWatch()
    onToolsWorkflowChanged: refreshCompletionWatch()
    onListVisibleChanged: refreshCompletionWatch()
    Component.onCompleted: {
        refreshCompletionWatch()
        Shell.setCanvasActive(canvasActive)
        Shell.client.setCanvasOverviewVisible(projectionVisible)
    }
    Component.onDestruction: {
        Shell.client.setCanvasOverviewVisible(false)
        Shell.setCanvasActive(false)
        Shell.client.stopRecentCompletion("workspace-recent")
        Shell.client.stopRecentCompletion("workspace-overview")
    }
    property string removalPath: ""
    property string removalId: ""
    property string removalName: ""
    property bool removalAvailable: false
    property string coverTarget: ""
    readonly property bool toolsWorkflow: Shell.workspaceWorkflow === "tools"
    readonly property bool overviewVisible: Shell.workspaceView === "overview"
                                            && Shell.client.openedPath !== ""
    property var modelEditor
    property int overviewMode: 0
    readonly property bool canvasActive: visible && overviewVisible && !toolsWorkflow
    onCanvasActiveChanged: {
        if (canvasActive && Shell.client.patchProject) overviewMode = 0
        Shell.setCanvasActive(canvasActive)
    }
    readonly property Item listFlick: toolsWorkflow && toolsLanding.item
                                      ? toolsLanding.item.projectFlick : projectTableList.view
    // 项目列表状态：全部来自只读投影，不写项目数据
    property var tableRows: []
    property var visibleRows: []
    property int selectedRow: -1
    property string selectedPath: ""
    property int activeFilter: 0   // 0 全部 / 1 陆战 / 2 空战 / 3 工具
    property string searchText: ""
    readonly property string workflowForNewProject: toolsWorkflow ? "tools" : "gsv"
    readonly property var filterCounts: {
        const counts = { all: tableRows.length, land: 0, air: 0, tools: 0 }
        for (let i = 0; i < tableRows.length; ++i) {
            const row = tableRows[i]
            if (row.workflow === "tools") counts.tools += 1
            else if (row.category === "land") counts.land += 1
            else if (row.category === "air") counts.air += 1
        }
        return counts
    }
    readonly property var selectedEntry: (selectedRow < 0 || selectedRow >= visibleRows.length)
                                         ? ({}) : visibleRows[selectedRow]
    // 只读当前选中项目的阶段。完成度的后台刷新不改变路径或身份，不会重发请求。
    property var recentLanes: []
    readonly property string detailTarget: visible && listVisible && selectedEntry.available
                                            && selectedEntry.workflow !== "tools"
                                            && selectedEntry.path !== Shell.client.openedPath
                                            ? selectedEntry.projectId + "\n" + selectedEntry.path : ""
    onDetailTargetChanged: {
        recentLanes = []
        if (detailTarget) Qt.callLater(requestDetailStages)
    }
    function requestDetailStages() {
        if (detailTarget) Shell.client.requestRecentStages(selectedEntry.path, selectedEntry.projectId)
    }
    // 概览只读聚合：project.workspace.canvas 的「说话人 × 站点」投影
    readonly property var stageKeys: ["dataset", "asr", "format", "training", "audition", "production"]
    readonly property var canvas: Shell.client.canvasOverview
    readonly property var lanes: canvas && canvas.lanes ? canvas.lanes : []
    readonly property bool canvasReady: !!(canvas && canvas.available)
    readonly property var openedProduction: canvasReady && canvas.production ? canvas.production : ({})
    // Workflow and audit share one visible projection. A hidden workspace does
    // not collect project statistics, even if its loader is still instantiated.
    readonly property bool projectionVisible: completionVisible && Shell.client.openedPath !== ""
        && (overviewVisible || (listVisible && selectedEntry.path === Shell.client.openedPath
                                && selectedEntry.projectId === Shell.client.openedProjectId))
    onProjectionVisibleChanged: Shell.client.setCanvasOverviewVisible(projectionVisible)
    readonly property int speakerRowCount: Math.max(lanes.length, Shell.client.openedSpeakers.length)

    // blockersDemoCount >= 0 仅给 blockersdemo 演示注入；生产路径永不设置
    property int blockersDemoCount: -1
    readonly property var demoBlockers: [
        { key: "asr", stage: "02", action: "annotate", severity: "warn",
          params: { count: 15 } },
        { key: "format", stage: "03", action: "dataset", severity: "warn",
          params: { done: 1, total: 3 } },
        { key: "training", stage: "04", action: "training", severity: "error",
          params: { reason: "CUDA out of memory (allocated 6.1 GiB)" } }
    ]
    readonly property var blockerRows: Shell.uiDriveEnabled && blockersDemoCount >= 0
        ? demoBlockers.slice(0, Math.max(0, Math.min(blockersDemoCount, demoBlockers.length)))
        : (Shell.client.canvasBlockers ? Shell.client.canvasBlockers : [])
    // 服务端投影可用 = 可以判定「无阻塞」；不可用只能显示「—/等待」，不宣称正常
    readonly property bool blockersKnown: (Shell.uiDriveEnabled && blockersDemoCount >= 0) || canvasReady
    readonly property int blockerVisibleCount: Math.min(3, blockerRows.length)
    readonly property int blockerOverflow: Math.max(0, blockerRows.length - 3)
    // 卡高度 = 卡头 44 + 行数×36 + 溢出条 26 + 内距 8；空态保持 96
    readonly property real blockerCardHeight: blockerRows.length === 0 ? 96
        : 44 + blockerVisibleCount * 36 + (blockerOverflow > 0 ? 26 : 0) + 8
    // 展开 260ms / 收起 200ms：由行数变化方向决定
    property bool blockerGrowing: true
    property int blockerSeenCount: 0
    onBlockerRowsChanged: {
        const next = blockerRows.length
        blockerGrowing = next >= blockerSeenCount
        blockerSeenCount = next
    }
    function blockerKind(row) {
        return row && row.key !== undefined ? String(row.key) : ""
    }
    function blockerTitle(row) {
        return I18n.text("project.workspace.blocker." + blockerKind(row) + ".title")
    }
    function blockerDetail(row) {
        const params = row && row.params !== undefined ? row.params : ({})
        return I18n.text("project.workspace.blocker." + blockerKind(row) + ".detail", params)
    }
    function blockerActionLabel(row) {
        const action = row && row.action !== undefined ? String(row.action) : ""
        if (action === "training")
            return I18n.text("project.workspace.blocker.action.training")
        if (action === "production")
            return I18n.text("project.workspace.blocker.action.production")
        if (action === "audit")
            return I18n.text("project.workspace.blocker.action.audit")
        return I18n.text("project.workspace.blocker.action.process")
    }
    function blockerColor(row) {
        return row && row.severity === "error" ? Shell.theme.failure : Shell.theme.warning
    }
    // 动作映射复用既有页面导航（不新增能力）；未知动作回落到音频制作
    function activateBlocker(row) {
        const action = row && row.action !== undefined ? String(row.action) : ""
        if (action === "annotate") workspace.overviewMode = 0
        else if (action === "dataset") Shell.setPage(2)
        else if (action === "training") Shell.setPage(3)
        else if (action === "audit") Shell.setPage(9)
        else Shell.showProduction()
    }

    function returnFromToolsEntry() {
        if (Shell.page === 7 && overviewVisible) {
            returnToCards()
            return true
        }
        return Shell.page === 7 && workspace.toolsWorkflow && toolsLanding.item !== null
               && toolsLanding.item.goBack()
    }
    readonly property bool waveWorkspaceOpen: toolsWorkflow && toolsLanding.item !== null && toolsLanding.item.waveActive
    property bool waveSurfaceVisible: true
    function confirmWorkspaceLeave() {
        return !waveWorkspaceOpen || toolsLanding.item.confirmWorkspaceLeave()
    }

    readonly property url defaultCover: "qrc:/assets/default-cover.png"
    property string returnPath: ""
    property real savedListY: 0
    property real sourceCardLift: 0
    property bool openingShutter: false
    property string shutterPhase: "idle"
    readonly property bool shutterActive: shutterPhase !== "idle"
    property real shutterAmount: 0
    property point shutterOrigin: Qt.point(width / 2, height / 2)
    property Item revealFocus: null
    readonly property real shutterRadius: Math.ceil(Math.hypot(
        Math.max(shutterOrigin.x, width - shutterOrigin.x),
        Math.max(shutterOrigin.y, height - shutterOrigin.y))) + 1

    function languageLabel(value) {
        if (value === "zh" || value === "en" || value === "jp" || value === "ja" || value === "ru")
            return I18n.text("project.wizard.language." + (value === "ja" ? "jp" : value))
        return value || I18n.text("project.workspace.unknown")
    }
    // 表格数字：千分位等宽；未知一律「—」，不补 0（只读投影纪律）
    function groupThousands(value) {
        const digits = String(Math.round(Number(value)))
        let out = ""
        let count = 0
        for (let i = digits.length - 1; i >= 0; --i) {
            out = digits[i] + out
            if (++count % 3 === 0 && i > 0) out = "," + out
        }
        return out
    }
    function fmtCount(value) {
        if (value === undefined || value === null || value < 0) return "—"
        return groupThousands(value)
    }
    function progressText(done, total) {
        if (done < 0 || total <= 0) return "—"
        return I18n.text("project.workspace.canvas.value.ratio",
                         {count: fmtCount(done), total: fmtCount(total)})
    }
    function categoryCode(row) {
        if (!row || row.path === undefined) return ""
        if (row.workflow === "tools") return "TOOLS"
        return String(row.category || "").toUpperCase()
    }
    function statusText(kind) {
        if (kind === "done") return I18n.text("project.workspace.canvas.status.done")
        if (kind === "active") return I18n.text("project.workspace.canvas.status.active")
        if (kind === "issue") return I18n.text("project.workspace.canvas.status.locked")
        return I18n.text("project.workspace.canvas.status.unknown")
    }
    // 最近项目表：C++ 只读投影（ServiceClient::recentProjectRow）→ 展示行数组
    function rebuildTable() {
        const model = Shell.client.recentModel
        const rows = []
        for (let i = 0; i < model.count; ++i) {
            const map = Shell.client.recentProjectRow(i)
            if (map && map.path !== undefined) {
                map.modelRow = i
                rows.push(map)
            }
        }
        tableRows = rows
        applyFilter()
    }
    function matchesFilter(row, filter) {
        if (filter === 1) return row.workflow !== "tools" && row.category === "land"
        if (filter === 2) return row.workflow !== "tools" && row.category === "air"
        if (filter === 3) return row.workflow === "tools"
        return true
    }
    function applyFilter() {
        const query = searchText.trim().toLowerCase()
        const out = []
        for (let i = 0; i < tableRows.length; ++i) {
            const row = tableRows[i]
            if (!matchesFilter(row, activeFilter)) continue
            if (query.length > 0
                    && String(row.name).toLowerCase().indexOf(query) < 0
                    && String(row.path).toLowerCase().indexOf(query) < 0) continue
            out.push(row)
        }
        visibleRows = out
        // 选择按路径保持：过滤/刷新后仍选中同一项目；否则优先选中已打开项目
        let wanted = -1
        for (let j = 0; j < out.length; ++j) {
            if (out[j].path === selectedPath) { wanted = j; break }
        }
        if (wanted < 0) {
            for (let k = 0; k < out.length; ++k) {
                if (out[k].path === Shell.client.openedPath) { wanted = k; break }
            }
        }
        if (wanted < 0 && out.length > 0) wanted = 0
        selectedRow = wanted
        selectedPath = wanted >= 0 ? out[wanted].path : ""
    }
    function selectRow(index) {
        if (index < 0 || index >= visibleRows.length) return
        selectedRow = index
        selectedPath = visibleRows[index].path
        const view = projectTableList.view
        if (view) view.currentIndex = index
    }
    // 行双击/回车：先选中再打开（沿用既有概览路由与快门动画）
    function openRow(index) {
        selectRow(index)
        openSelected()
    }
    function rowForPath(path) {
        if (path === "" || !projectTableList.view) return null
        const view = projectTableList.view
        for (let i = 0; i < view.count; ++i) {
            const item = view.itemAtIndex(i)
            if (item && item.modelData && item.modelData.path === path) return item
        }
        return null
    }
    function cardForPath(path) { return rowForPath(path) }
    function cardCenter(card) {
        return card.mapToItem(workspace, card.width / 2, card.height / 2)
    }
    function fallbackOrigin() { return Qt.point(width / 2, height / 2) }
    function openSelected() {
        if (shutterActive || !Shell.client.canOpen || Shell.client.busy) return
        if (selectedRow < 0 || selectedRow >= visibleRows.length) return
        const row = visibleRows[selectedRow]
        if (!row.available) return
        returnPath = row.path
        savedListY = projectTableList.view ? projectTableList.view.contentY : 0
        const item = rowForPath(row.path)
        if (!Shell.theme.animationsEnabled || !item) {
            Shell.client.openRecentForOverview(row.modelRow)
            return
        }
        shutterOrigin = cardCenter(item)
        sourceCardLift = 0
        revealFocus = projectTableList.view
        openingShutter = true
        shutterPhase = "coverOpen"
        shutterCurtain.forceActiveFocus()
        shutterCover.start()
    }
    function returnToCards() {
        if (shutterActive) return
        // A project opened from a descriptor has no originating tile. Don't
        // reuse the preceding animation's origin for that unrelated project.
        const row = cardForPath(returnPath === Shell.client.openedPath ? returnPath : "")
        if (!Shell.theme.animationsEnabled) {
            Shell.showRecentProjects()
            restoreTimer.fromCard = row !== null
            restoreTimer.restart()
            return
        }
        openingShutter = false
        shutterPhase = "coverReturn"
        shutterCurtain.forceActiveFocus()
        shutterCover.start()
    }
    function restoreList(fromCard) {
        if (Shell.page !== 7 || overviewVisible) return
        const row = fromCard ? rowForPath(returnPath) : null
        const flick = listFlick
        if (row && flick) {
            const last = Math.max(0, flick.contentHeight - flick.height)
            flick.contentY = Math.max(0, Math.min(last, savedListY))
            let p = cardCenter(row)
            const viewport = flick.mapToItem(workspace, 0, 0)
            if (p.y < viewport.y || p.y > viewport.y + flick.height) {
                flick.contentY = Math.max(0, Math.min(last,
                    flick.contentY + p.y - viewport.y - flick.height / 2))
                p = cardCenter(row)
            }
            shutterOrigin = p
        } else {
            shutterOrigin = fallbackOrigin()
        }
        revealFocus = row || flick
        returnPath = ""
        if (shutterPhase === "waitingReturn") beginReveal()
        else focusRevealed()
    }
    function focusRevealed() {
        if (revealFocus && revealFocus.visible) revealFocus.forceActiveFocus()
        revealFocus = null
    }
    function beginReveal() {
        if (shutterPhase !== "waitingOpen" && shutterPhase !== "waitingReturn") return
        // Keep full cover until the swapped scene has had a layout pass.
        shutterPhase = "revealing"
        Qt.callLater(function() {
            if (shutterPhase === "revealing") shutterReveal.start()
        })
    }
    function applyCoveredRoute() {
        if (shutterPhase === "coverOpen") {
            shutterPhase = "waitingOpen"
            const row = cardForPath(returnPath)
            if (row && row.modelData && row.modelData.available
                    && Shell.client.canOpen && !Shell.client.busy)
                Shell.client.openRecentForOverview(row.modelData.modelRow)
            else
                beginReveal()
        } else if (shutterPhase === "coverReturn") {
            shutterPhase = "waitingReturn"
            const fromCard = returnPath === Shell.client.openedPath
            Shell.showRecentProjects()
            restoreTimer.fromCard = fromCard
            restoreTimer.restart()
        }
    }
    function resetShutter() {
        restoreTimer.stop()
        shutterCover.stop()
        shutterReveal.stop()
        shutterAmount = 0
        shutterPhase = "idle"
        revealFocus = null
    }

    // ── 概览六区 / 详情面板共用：只读聚合，缺数据一律「—」，不编数字 ──
    function laneStation(lane, key) {
        if (!lane || !lane.stations) return null
        const value = lane.stations[key]
        return value ? value : null
    }
    function hasCount(station) {
        return !!station && station.count !== null && station.count !== undefined
    }
    function hasTotal(station) {
        return !!station && station.total !== null && station.total !== undefined
               && Number(station.total) > 0
    }
    // 阶段 01–06：跨说话人求和；状态优先级 active > done > idle > unknown
    function stageInfo(key, rows) {
        const source = rows || lanes
        let count = 0
        let total = 0
        let countKnown = false
        let totalKnown = false
        const states = []
        for (let i = 0; i < source.length; ++i) {
            const station = laneStation(source[i], key)
            if (!station) continue
            states.push(station.state ? station.state : "unknown")
            if (hasCount(station)) { count += Number(station.count); countKnown = true }
            if (hasTotal(station)) { total += Number(station.total); totalKnown = true }
        }
        let state = "unknown"
        if (states.length > 0) {
            if (states.indexOf("active") >= 0) state = "active"
            else if (states.every(function(value) { return value === "done" })) state = "done"
            else if (states.every(function(value) { return value === "idle" })) state = "idle"
            else if (states.indexOf("done") >= 0) state = "active"
        }
        const ratio = state === "done" ? 1.0
                    : (countKnown && totalKnown ? Math.max(0, Math.min(1, count / total)) : 0)
        return { key: key, state: state,
                 count: countKnown ? count : -1, total: totalKnown ? total : -1,
                 ratio: ratio }
    }
    function stageMeta(info) {
        if (!info || info.count < 0) return "—"
        if (info.key === "dataset")
            return I18n.text("project.workspace.canvas.value.segments", {count: fmtCount(info.count)})
        if (info.total > 0)
            return I18n.text("project.workspace.canvas.value.ratio",
                             {count: fmtCount(info.count), total: fmtCount(info.total)})
        return I18n.text("project.workspace.canvas.value.items", {count: fmtCount(info.count)})
    }
    function stageBadgeKind(info) {
        if (!info) return ""
        if (info.state === "done") return "done"
        if (info.state === "active") return "on"
        return ""
    }
    function stageBadgeText(info) {
        if (!info) return I18n.text("project.workspace.canvas.status.unknown")
        if (info.state === "done") return I18n.text("project.workspace.canvas.status.done")
        if (info.state === "active")
            return info.total > 0 && info.count > 0 && info.count < info.total
                 ? I18n.text("training.task.status.partial")
                 : I18n.text("project.workspace.canvas.status.active")
        if (info.state === "idle") return I18n.text("project.workspace.canvas.status.idle")
        return I18n.text("project.workspace.canvas.status.unknown")
    }
    function detailStageInfo(key) {
        const row = selectedEntry
        if (!row.available) return null
        if (row.path === Shell.client.openedPath && canvasReady && canvas.project.id === row.projectId)
            return key === "production" ? canvas.production : stageInfo(key)
        if (key !== "production") return recentLanes.length ? stageInfo(key, recentLanes) : null
        if (row.completionState !== "ready" || row.completionTotal <= 0 || row.completionDone < 0) return null
        // 未打开的项目只知道成品数，0 个成品不代表没有在轨素材。
        return { state: row.completionDone === row.completionTotal ? "done" : row.completionDone ? "active" : "unknown",
                 count: row.completionDone, total: row.completionTotal, exportsOnly: true }
    }
    function detailValue(entry, field) {
        if (!entry || entry.path === undefined) return "—"
        if (field === "path") return entry.path !== "" ? entry.path : "—"
        if (field === "createdAtLabel") return entry.createdAtLabel !== "" ? entry.createdAtLabel : "—"
        if (field === "slotText") {
            if (entry.completionTotal > 0) return fmtCount(entry.completionTotal)
            if (entry.path === Shell.client.openedPath) {
                const total = completionTotalSlots()
                if (total > 0) return fmtCount(total)
            }
            return "—"
        }
        if (field === "speakerText") return entry.speakers > 0 ? String(entry.speakers) : "—"
        return "—"
    }
    function completionTotalSlots() {
        const total = openedProduction.total
        return (total === null || total === undefined) ? -1 : Number(total)
    }
    function completionDoneSlots() {
        const done = openedProduction.count
        return (done === null || done === undefined) ? -1 : Number(done)
    }
    function completionRatio() {
        const total = completionTotalSlots()
        const done = completionDoneSlots()
        if (total <= 0 || done < 0) return 0
        return Math.max(0, Math.min(1, done / total))
    }
    function completionPercentText() {
        if (completionTotalSlots() <= 0) return "—"
        return Math.round(completionRatio() * 100) + "%"
    }
    function completionPendingSlots() {
        const total = completionTotalSlots()
        const done = completionDoneSlots()
        if (total <= 0 || done < 0) return -1
        return Math.max(0, total - done)
    }
    readonly property string openedStatusKind: {
        const total = completionTotalSlots()
        const done = completionDoneSlots()
        if (total <= 0) return "unknown"
        return done >= total ? "done" : "active"
    }
    function laneProduction(lane) {
        const station = lane && lane.production ? lane.production : laneStation(lane, "production")
        if (!station) return { count: -1, total: -1, ratio: 0 }
        const count = hasCount(station) ? Number(station.count) : -1
        const total = hasTotal(station) ? Number(station.total) : -1
        return { count: count, total: total,
                 ratio: (count >= 0 && total > 0) ? Math.max(0, Math.min(1, count / total)) : 0 }
    }
    function laneName(lane, index) {
        const names = Shell.client.openedSpeakers
        if (names && index < names.length && names[index]) return names[index]
        return lane && lane.name ? lane.name : "—"
    }
    function openRowMenu(index) {
        if (index < 0 || index >= visibleRows.length) return
        rowMenu.entry = visibleRows[index]
        rowMenu.popup()
    }
    onOverviewVisibleChanged: {
        refreshCompletionWatch()
        if (overviewVisible && shutterPhase === "waitingOpen") {
            revealFocus = overviewLoader.item ? overviewLoader.item.continueButton : null
            beginReveal()
        }
    }
    Connections {
        target: Shell.client
        function onProjectOpenFailed() { workspace.beginReveal() }
        function onRecentStagesReady(path, projectId, rows) {
            if (workspace.detailTarget && workspace.selectedEntry.path === path
                    && workspace.selectedEntry.projectId === projectId)
                workspace.recentLanes = rows
        }
        function onProjectOpened() {
            if (Shell.client.openedWorkflow === "gsv") workspace.overviewMode = 0
            Shell.client.refreshCanvasOverview()
        }
        function onProjectLocationSelectionRequested() { workspace.beginReveal() }
        function onProjectLocationConfirmationRequested() { workspace.beginReveal() }
    }
    Connections {
        target: Shell
        function onPageChanged() {
            if (Shell.page !== 7 && workspace.shutterActive) workspace.resetShutter()
        }
    }
    Timer {
        id: restoreTimer
        property bool fromCard: false
        // Scroll bounds depend on the taller list header. Wait for that
        // layout to polish before clamping or recomputing the card center.
        interval: 34
        onTriggered: workspace.restoreList(fromCard)
    }
    NumberAnimation {
        id: shutterCover
        target: workspace
        property: "shutterAmount"
        from: 0; to: 1; duration: 280
        easing.type: Easing.InOutCubic
        onFinished: workspace.applyCoveredRoute()
    }
    NumberAnimation {
        id: shutterReveal
        target: workspace
        property: "shutterAmount"
        from: 1; to: 0; duration: 320
        easing.type: Easing.InOutCubic
        onFinished: {
            workspace.shutterPhase = "idle"
            workspace.focusRevealed()
        }
    }

    component CoverFrame: Item {
        property url imageSource
        clip: true
        Rectangle { anchors.fill: parent; color: Shell.theme.tint; radius: 8 }
        Image {
            anchors.fill: parent
            source: parent.imageSource
            fillMode: Image.PreserveAspectCrop
            asynchronous: true
        }
    }
    component MetaChip: Rectangle {
        property alias label: chipText.text
        implicitWidth: chipText.implicitWidth + 13
        implicitHeight: 23
        radius: 5
        color: Shell.theme.tint
        border.width: 1
        border.color: Shell.theme.border
        Text {
            id: chipText
            anchors.centerIn: parent
            color: Shell.theme.accentText
            font.pixelSize: Shell.theme.fontMicro
        }
    }
    // 共用原子件
    component WBtn: Rectangle {
        id: wbtn
        property string label
        property bool primary: false
        property bool small: false
        signal activated()
        implicitWidth: wLabel.implicitWidth + (small ? 18 : 22)
        implicitHeight: small ? 26 : 30
        radius: 8
        color: !enabled ? Shell.theme.surfaceAlt
              : primary ? (wMouse.containsPress ? Shell.theme.accentPressed
                          : wMouse.containsMouse ? Shell.theme.accentHover : Shell.theme.accent)
              : wMouse.containsPress ? Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                                               Shell.theme.accent.b, 0.14)
              : wMouse.containsMouse ? Shell.theme.hover : Shell.theme.surface
        border.width: 1
        border.color: activeFocus ? Shell.theme.focusRing
                      : !enabled ? Shell.theme.border
                      : primary ? (wMouse.containsMouse ? Shell.theme.accentHover : Shell.theme.accent)
                      : wMouse.containsMouse ? Shell.theme.accent : Shell.theme.borderStrong
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: label
        Text {
            id: wLabel
            anchors.centerIn: parent
            text: wbtn.label
            textFormat: Text.PlainText
            color: !wbtn.enabled ? Shell.theme.textDisabled
                  : wbtn.primary ? Shell.theme.onAccent : Shell.theme.text
            font.pixelSize: wbtn.small ? 11 : 11.5
            font.weight: 600
        }
        Keys.onPressed: function(event) {
            if (wbtn.enabled && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                                 || event.key === Qt.Key_Space)) {
                wbtn.activated()
                event.accepted = true
            }
        }
        MouseArea {
            id: wMouse
            anchors.fill: parent
            hoverEnabled: true
            enabled: wbtn.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: { wbtn.forceActiveFocus(); wbtn.activated() }
        }
    }

    component WBadge: Rectangle {
        id: wbadge
        property string label
        property string kind: ""   // "" | done | on | bad | wait | lock
        implicitWidth: wBadgeRow.implicitWidth + 16
        implicitHeight: 20
        radius: 10
        color: kind === "done" ? "#eef5ef"
             : kind === "on" ? Shell.theme.tint
             : kind === "bad" ? Shell.theme.failureTint
             : kind === "wait" ? Shell.theme.warningBadgeBg
             : Shell.theme.surfaceAlt
        border.width: 1
        border.color: kind === "done" ? "#cfe2d3"
                    : kind === "on" ? Qt.tint(Shell.theme.surface,
                                              Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                                                      Shell.theme.accent.b, 0.30))
                    : kind === "bad" ? Shell.theme.failureBorder
                    : kind === "wait" ? Qt.tint(Shell.theme.surface, Qt.rgba(0.91, 0.82, 0.62, 0.55))
                    : Shell.theme.border
        Row {
            id: wBadgeRow
            anchors.centerIn: parent
            spacing: 4
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: 5
                height: 5
                radius: 2.5
                color: wbadge.kind === "done" ? Shell.theme.success
                     : wbadge.kind === "on" ? Shell.theme.accent
                     : wbadge.kind === "bad" ? Shell.theme.failure
                     : wbadge.kind === "wait" ? Shell.theme.warning
                     : Shell.theme.textDisabled
            }
            Text {
                text: wbadge.label
                textFormat: Text.PlainText
                color: wbadge.kind === "done" ? Shell.theme.success
                     : wbadge.kind === "on" ? Shell.theme.accent
                     : wbadge.kind === "bad" ? Shell.theme.failure
                     : wbadge.kind === "wait" ? Shell.theme.warning
                     : Shell.theme.textDisabled
                font.pixelSize: 10
                font.weight: 600
            }
        }
    }

    // .chip：26px 胶囊、11.5px、横 11px、计数 mono 10
    component WChip: Rectangle {
        id: wchip
        property string label
        property string countText: ""
        property bool on: false
        signal activated()
        implicitWidth: wChipRow.implicitWidth + 22
        implicitHeight: 26
        radius: 13
        color: on ? Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g, Shell.theme.accent.b, 0.12)
                  : (wChipMouse.containsMouse ? Shell.theme.hover : Shell.theme.surface)
        border.width: 1
        border.color: on ? Qt.tint(Shell.theme.surface,
                                   Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                                           Shell.theme.accent.b, 0.30))
                         : Shell.theme.border
        Row {
            id: wChipRow
            anchors.centerIn: parent
            spacing: 6
            Text {
                text: wchip.label
                textFormat: Text.PlainText
                color: wchip.on ? Shell.theme.text : Shell.theme.textSecondary
                font.pixelSize: 12
                font.weight: wchip.on ? 600 : 400
            }
            Text {
                visible: wchip.countText !== ""
                text: wchip.countText
                textFormat: Text.PlainText
                color: Shell.theme.textDisabled
                font.pixelSize: 10
                font.family: "Consolas"
            }
        }
        MouseArea {
            id: wChipMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: wchip.activated()
        }
    }

    component WCard: Rectangle {
        id: wcard
        property string title
        property string countText: ""
        property string rightText: ""
        // 卡头高度
        property int headerHeight: 38
        default property alias contentData: wcardBody.data
        radius: 12
        color: Shell.theme.surface
        border.width: 1
        border.color: Shell.theme.border
        ColumnLayout {
            anchors.fill: parent
            spacing: 0
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: wcard.headerHeight
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 14
                    anchors.rightMargin: 14
                    spacing: 8
                    Text {
                        text: wcard.title
                        textFormat: Text.PlainText
                        color: Shell.theme.text
                        font.pixelSize: 13
                        font.weight: Font.Bold
                    }
                    Text {
                        visible: wcard.countText !== ""
                        text: wcard.countText
                        textFormat: Text.PlainText
                        color: Shell.theme.textDisabled
                        font.pixelSize: 11
                        font.family: "Consolas"
                    }
                    Item { Layout.fillWidth: true }
                    Text {
                        text: wcard.rightText
                        textFormat: Text.PlainText
                        color: Shell.theme.textDisabled
                        font.pixelSize: 11
                        font.family: "Consolas"
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 1
                color: Shell.theme.border
            }
            Item {
                id: wcardBody
                Layout.fillWidth: true
                Layout.fillHeight: true
            }
        }
    }

    FileDialog {
        id: coverDialog
        title: I18n.language !== "" ? I18n.text("home.cover_change") : ""
        nameFilters: [Shell.settings.labelFilterImages]
        onAccepted: Shell.client.setProjectCover(workspace.coverTarget, selectedFile)
    }
    Popup {
        id: renameDialog
        objectName: "toolsProjectRenameDialog"
        property string targetPath
        property string targetId
        property string initialName
        property bool saving: false
        property string failure
        modal: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(450, workspace.width - 40)
        padding: 22
        closePolicy: saving ? Popup.NoAutoClose : Popup.CloseOnEscape | Popup.CloseOnPressOutside
        function edit(card) {
            targetPath = card.path
            targetId = card.projectId
            initialName = card.name
            renameName.text = initialName
            saving = false
            failure = ""
            open()
        }
        function save() {
            if (!renameSave.enabled) return
            saving = true
            failure = ""
            Shell.client.renameToolProject(targetPath, targetId, renameName.text.trim())
        }
        onOpened: { renameName.forceActiveFocus(); renameName.selectAll() }
        Connections {
            target: Shell.client
            function onRenameFinished(path, success) {
                if (!renameDialog.opened || path !== renameDialog.targetPath) return
                renameDialog.saving = false
                if (success) renameDialog.close()
                else renameDialog.failure = Shell.client.lastError
            }
        }
        background: Rectangle { color: Shell.theme.surface; radius: Shell.theme.radiusMd; border.color: Shell.theme.border }
        contentItem: ColumnLayout {
            spacing: 12
            Text { text: I18n.text("module.tools.voice.rename"); color: Shell.theme.text; font.pixelSize: 18; font.weight: Font.DemiBold }
            FxTextField {
                id: renameName
                objectName: "toolsProjectRenameName"
                Layout.fillWidth: true
                maximumLength: 100
                enabled: !renameDialog.saving
                Accessible.name: I18n.text("project.wizard.field.name")
                onAccepted: renameDialog.save()
            }
            Text {
                Layout.fillWidth: true; visible: text.length > 0
                text: renameDialog.failure; textFormat: Text.PlainText
                wrapMode: Text.Wrap; color: Shell.theme.failure
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                FxButton { label: I18n.text("settings.cancel"); enabled: !renameDialog.saving; onActivated: renameDialog.close() }
                PrimaryButton {
                    id: renameSave
                    objectName: "toolsProjectRenameSave"
                    label: I18n.text("settings.save")
                    enabled: !renameDialog.saving && renameName.text.trim() !== "" && renameName.text.trim() !== renameDialog.initialName
                    onActivated: renameDialog.save()
                }
            }
        }
    }
    FileDialog {
        id: lyricsImportDialog
        objectName: "workspaceLandWorkbookDialog"
        property string projectPath
        property string speakerId
        title: I18n.language !== "" ? I18n.text("project.workspace.lyrics_import_title") : ""
        fileMode: FileDialog.OpenFile
        nameFilters: [I18n.language !== "" ? I18n.text("project.workspace.lyrics_filter") : ""]
        onAccepted: if (projectPath === Shell.client.openedPath)
                        Shell.client.importProjectLyrics(selectedFile, speakerId)
    }

    component DetailCard: Rectangle {
        id: detailCard
        property string title
        default property alias content: cardBody.data
        Layout.fillWidth: true
        implicitHeight: cardColumn.implicitHeight + 34
        color: Shell.theme.surface
        radius: Shell.theme.radiusLg
        border.width: 1
        border.color: Shell.theme.border
        ColumnLayout {
            id: cardColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.leftMargin: 16
            anchors.rightMargin: 16
            anchors.topMargin: 14
            spacing: 10
            Text {
                Layout.fillWidth: true
                text: detailCard.title
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontCaption
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
            }
            ColumnLayout {
                id: cardBody
                Layout.fillWidth: true
                spacing: 10
            }
        }
    }

    component DetailRow: RowLayout {
        id: detailRow
        property string label
        property string value
        Layout.fillWidth: true
        spacing: 6
        Text {
            Layout.preferredWidth: 96
            Layout.alignment: Qt.AlignTop
            text: detailRow.label
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.pixelSize: Shell.theme.fontCaption
            wrapMode: Text.WordWrap
        }
        TextEdit {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            Layout.preferredHeight: contentHeight
            text: detailRow.value
            textFormat: TextEdit.PlainText
            color: Shell.theme.text
            font.pixelSize: Shell.theme.fontBody
            readOnly: true
            selectByMouse: true
            wrapMode: TextEdit.Wrap
        }
    }

    Popup {
        id: removeDialog
        objectName: "workspaceRemoveDialog"
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(620, workspace.width - 40)
        padding: 24
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        onOpened: removeCancel.forceActiveFocus()
        onClosed: {
            workspace.removalPath = ""
            workspace.removalId = ""
            workspace.removalName = ""
            workspace.removalAvailable = false
        }
        background: Rectangle {
            color: Shell.theme.surface
            radius: 14
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: 16
            Text {
                Layout.fillWidth: true
                text: I18n.language !== "" ? I18n.text("project.workspace.remove_title") : ""
                color: Shell.theme.text
                font.pixelSize: 19
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
            }
            Text {
                Layout.fillWidth: true
                text: I18n.language !== "" ? I18n.text("project.workspace.remove_info", {
                      name: workspace.removalName, path: workspace.removalPath}) : ""
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: Shell.theme.fontBody
                wrapMode: Text.WrapAnywhere
            }
            Text {
                Layout.fillWidth: true
                text: I18n.language !== "" ? I18n.text("project.workspace.remove_hint") : ""
                color: Shell.theme.textSecondary
                font.pixelSize: 13
                wrapMode: Text.WordWrap
            }
            Flow {
                Layout.fillWidth: true
                Layout.preferredHeight: implicitHeight
                spacing: 8
                ProjectHeader.ActionButton {
                    objectName: "workspaceForgetConfirm"
                    label: I18n.language !== "" ? I18n.text("project.workspace.remove_keep") : ""
                    enabled: Shell.client.state === "ready" && !Shell.client.busy
                    onActivated: {
                        Shell.client.forgetRecent(workspace.removalPath)
                        removeDialog.close()
                    }
                }
                ProjectHeader.ActionButton {
                    objectName: "workspaceDeleteConfirm"
                    label: I18n.language !== "" ? I18n.text("project.workspace.remove_files") : ""
                    enabled: Shell.client.state === "ready" && !Shell.client.busy
                             && workspace.removalAvailable && workspace.removalId !== ""
                    onActivated: {
                        Shell.client.removeProject(workspace.removalPath, workspace.removalId)
                        removeDialog.close()
                    }
                }
                ProjectHeader.ActionButton {
                    id: removeCancel
                    objectName: "workspaceRemoveCancel"
                    label: I18n.language !== "" ? I18n.text("home.cancel") : ""
                    onActivated: removeDialog.close()
                }
            }
        }
    }

    // ：项目设置是页头按钮（弹窗），不再常驻右栏；台词表与语音模型入口收进这里
    Popup {
        id: projectSettingsPopup
        objectName: "workspaceSettingsPopup"
        modal: true
        dim: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(560, workspace.width - 48)
        padding: 22
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        property string chosenSpeaker: ""
        readonly property var speakerIds: Shell.client.openedSpeakerIds
        readonly property string targetSpeaker: {
            if (speakerIds.length === 1) return speakerIds[0]
            const choices = [chosenSpeaker, Shell.infer.productionSpeakerId,
                             Shell.training.currentSpeakerId, Shell.client.openedResumeSpeakerId]
            return choices.find(id => id && speakerIds.indexOf(id) >= 0) || ""
        }
        Connections {
            target: Shell.client
            function onProjectOpened() { projectSettingsPopup.chosenSpeaker = "" }
        }
        background: Rectangle {
            color: Shell.theme.surface
            radius: 14
            border.width: 1
            border.color: Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: 16
            Text {
                Layout.fillWidth: true
                text: I18n.language !== "" ? I18n.text("project.workspace.project_settings") : ""
                color: Shell.theme.text
                font.pixelSize: 19
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
            }
            GridLayout {
                Layout.fillWidth: true
                columns: 2
                columnSpacing: 16
                rowSpacing: 10
                DetailRow {
                    Layout.fillWidth: true
                    label: I18n.language !== "" ? I18n.text("project.workspace.category") : ""
                    value: I18n.language !== "" ? I18n.text(Shell.client.openedWorkflow === "tools"
                           ? "nav.tools" : Shell.client.openedCategory === "air"
                           ? "category.air" : "category.land") : ""
                }
                DetailRow {
                    Layout.fillWidth: true
                    label: I18n.language !== "" ? I18n.text("project.workspace.language") : ""
                    value: workspace.languageLabel(Shell.client.openedLanguage)
                }
                DetailRow {
                    Layout.fillWidth: true
                    label: I18n.language !== "" ? I18n.text("project.workspace.created_at") : ""
                    value: Shell.client.openedCreatedAtLabel !== "" ? Shell.client.openedCreatedAtLabel
                           : I18n.language !== "" ? I18n.text("project.workspace.unrecorded") : ""
                }
                DetailRow {
                    Layout.fillWidth: true
                    label: I18n.language !== "" ? I18n.text("project.workspace.location") : ""
                    value: Shell.client.openedPath
                }
            }
            // 台词表状态与导入（陆战既有功能入口，对象名不变）
            ColumnLayout {
                Layout.fillWidth: true
                visible: !workspace.toolsWorkflow
                spacing: 8
                Text {
                    Layout.fillWidth: true
                    text: I18n.language !== "" ? I18n.text("project.workspace.lyrics") : ""
                    color: Shell.theme.text
                    font.pixelSize: 12
                    font.weight: Font.DemiBold
                }
                Text {
                    Layout.fillWidth: true
                    text: I18n.language !== "" ? I18n.text(Shell.client.openedCategory === "air"
                          ? "project.workspace.air_lyrics"
                          : Shell.client.openedLyricsStatus === "pending_import"
                            ? "project.workspace.lyrics_pending" : "project.workspace.lyrics_saved") : ""
                    color: Shell.theme.accentText
                    font.pixelSize: Shell.theme.fontCaption
                    font.weight: Font.DemiBold
                    wrapMode: Text.WordWrap
                }
                Text {
                    Layout.fillWidth: true
                    text: I18n.language !== "" ? Shell.client.openedCategory === "air"
                          ? I18n.text("project.workspace.air_lyrics_hint")
                          : Shell.client.openedLyricsStatus === "pending_import"
                            ? I18n.text("project.workspace.lyrics_pending_hint")
                            : I18n.text("project.workspace.lyrics_saved_hint", {value0:
                              Shell.client.openedLyricsOriginalFilename !== ""
                              ? Shell.client.openedLyricsOriginalFilename : I18n.text("project.workspace.unknown")}) : ""
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.WordWrap
                }
                Text {
                    objectName: "workspaceLyricsImportStatus"
                    Layout.fillWidth: true
                    visible: Shell.client.lyricsImportStatus !== ""
                    text: Shell.client.lyricsImportStatus
                    textFormat: Text.PlainText
                    color: Shell.theme.textSecondary
                    font.pixelSize: Shell.theme.fontMicro
                    wrapMode: Text.WordWrap
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    FxComboBox {
                        objectName: "workspaceLyricsSpeaker"
                        visible: Shell.client.openedCategory === "land"
                                 && projectSettingsPopup.speakerIds.length > 1
                        Layout.preferredWidth: 190
                        Layout.alignment: Qt.AlignVCenter
                        model: Shell.client.openedSpeakers
                        currentIndex: projectSettingsPopup.speakerIds.indexOf(
                                          projectSettingsPopup.targetSpeaker)
                        label: I18n.text("project.workspace.lyrics_speaker", {
                            name: currentIndex >= 0 ? model[currentIndex]
                                  : I18n.text("project.workspace.lyrics_choose_speaker")
                        })
                        accessibleName: label
                        elideOptions: true
                        enabled: !Shell.client.lyricsImportBusy
                        onActivated: index => projectSettingsPopup.chosenSpeaker =
                                             projectSettingsPopup.speakerIds[index]
                    }
                    PrimaryButton {
                        objectName: "workspaceImportLandLyrics"
                        Layout.alignment: Qt.AlignVCenter
                        visible: Shell.client.openedCategory === "land"
                        enabled: Shell.client.canOpen && !Shell.client.lyricsImportBusy
                                 && projectSettingsPopup.targetSpeaker !== ""
                        label: I18n.language !== "" ? I18n.text("project.workspace.lyrics_import") : ""
                        onActivated: {
                            lyricsImportDialog.projectPath = Shell.client.openedPath
                            lyricsImportDialog.speakerId = projectSettingsPopup.targetSpeaker
                            lyricsImportDialog.open()
                        }
                    }
                    Item { Layout.fillWidth: true }
                }
            }
            FxButton {
                objectName: "projectTtsMenu"
                visible: !workspace.toolsWorkflow
                label: I18n.text("project.tts.menu")
                onActivated: Shell.showSpeakerPreselection("")
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Item { Layout.fillWidth: true }
                FxButton {
                    label: I18n.text("settings.cancel")
                    onActivated: projectSettingsPopup.close()
                }
            }
        }
    }

    Rectangle { anchors.fill: parent; color: Shell.theme.bg }
    // 的背景是纯 --bg
    ContinuousSpaceBackdrop {
        anchors.fill: parent
        visible: false
        retreat: workspace.landingArrival
        surfaceWash: true
        projectPlane: true
    }
    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        ProjectHeader {
            Layout.fillWidth: true
            Layout.preferredHeight: implicitHeight
            // 的页头在页面内容里；全局导航条只留给工具枢纽（工具工作流）
            visible: workspace.toolsWorkflow && !workspace.overviewVisible && !workspace.waveWorkspaceOpen
            workflow: Shell.workspaceWorkflow
            recentButtonVisible: true
            overviewButtonVisible: false
            onProjectListRequested: Shell.showRecentProjects()
        }
        FailureBar {
            Layout.fillWidth: true
            visible: Shell.client.hasError
            text: Shell.client.lastError
            actionLabel: I18n.homeClose
            onActionTriggered: Shell.client.clearError()
        }
        Item {
            id: workspaceContent
            objectName: "workspaceContent"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            Loader {
                id: toolsLanding
                objectName: "workspaceToolsLanding"
                anchors.fill: parent
                visible: workspace.toolsWorkflow && !workspace.overviewVisible
                // Keep the update desk and its unsaved text alive behind the project workflow.
                active: (workspace.toolsWorkflow || Shell.client.patchProject) && Shell.page !== 0
                // 工具枢纽是独立入口页
                opacity: workspace.toolsWorkflow ? 1 : workspace.recentReveal
                Behavior on opacity {
                    enabled: Shell.theme.animationsEnabled
                    NumberAnimation { duration: 200; easing.type: Easing.OutCubic }
                }
                transform: Translate {
                    y: workspace.toolsWorkflow ? 0 : 10 * (1 - workspace.recentReveal)
                }
                sourceComponent: ToolsModuleHub {
                    modelEditor: workspace.modelEditor
                    waveSurfaceVisible: workspace.waveSurfaceVisible
                    onCategoryRequested: function(category) {
                        if (Shell.projectWizard.active || Shell.client.state !== "ready" || Shell.client.busy) return
                        Shell.projectWizard.begin("tools")
                        Shell.projectWizard.setCategory(category)
                    }
                }
            }
            // 项目列表
            Item {
                id: projectListPage
                objectName: "workspaceProjectListPage"
                anchors.fill: parent
                visible: !workspace.toolsWorkflow && !workspace.overviewVisible

                FileDialog {
                    id: openProjectDialog
                    title: I18n.language !== "" ? I18n.text("project.workspace.open_descriptor") : ""
                    fileMode: FileDialog.OpenFile
                    nameFilters: [I18n.language !== "" ? I18n.text("project.workspace.descriptor_filter") : ""]
                    onAccepted: Shell.openWorkspaceFolder(selectedFile)
                }

                // 行右键菜单：保留既有入口（封面 / 重命名 / 恢复 / 迁移 / 移除）
                Menu {
                    id: rowMenu
                    property var entry: ({})
                    MenuItem {
                        text: I18n.language !== "" ? I18n.text("project.workspace.open_directory") : ""
                        onTriggered: Shell.openLocalPath(rowMenu.entry.path)
                    }
                    MenuItem {
                        text: I18n.language !== "" ? I18n.text("home.cover_change") : ""
                        visible: rowMenu.entry.available === true
                        height: visible ? implicitHeight : 0
                        onTriggered: {
                            workspace.coverTarget = rowMenu.entry.path
                            coverDialog.open()
                        }
                    }
                    MenuItem {
                        text: I18n.language !== "" ? I18n.text("home.cover_reset") : ""
                        visible: rowMenu.entry.available === true
                                 && rowMenu.entry.coverUrl !== undefined
                                 && String(rowMenu.entry.coverUrl) !== ""
                        height: visible ? implicitHeight : 0
                        onTriggered: Shell.client.resetProjectCover(rowMenu.entry.path)
                    }
                    MenuItem {
                        objectName: "toolsProjectRename"
                        text: I18n.text("module.tools.voice.rename")
                        visible: rowMenu.entry.workflow === "tools" && rowMenu.entry.available === true
                        height: visible ? implicitHeight : 0
                        onTriggered: renameDialog.edit(rowMenu.entry)
                    }
                    MenuItem {
                        text: I18n.language !== "" ? I18n.text("home.manage_restore") : ""
                        visible: rowMenu.entry.errorCode === "project_needs_restore"
                        height: visible ? implicitHeight : 0
                        onTriggered: Shell.client.restoreProject(rowMenu.entry.path,
                                                                 rowMenu.entry.projectId)
                    }
                    MenuItem {
                        text: I18n.language !== "" ? I18n.text("components.migrate") : ""
                        enabled: rowMenu.entry.available === true
                                 && rowMenu.entry.path === Shell.client.openedPath
                                 && !Shell.hasActiveWork
                        onTriggered: Shell.openMigrationTool(rowMenu.entry.path)
                    }
                    MenuItem {
                        text: I18n.language !== "" ? I18n.text("project.workspace.remove_title") : ""
                        onTriggered: {
                            workspace.removalPath = rowMenu.entry.path
                            workspace.removalId = rowMenu.entry.projectId
                            workspace.removalName = rowMenu.entry.name
                            workspace.removalAvailable = rowMenu.entry.available === true
                            removeDialog.open()
                        }
                    }
                }

                // 行右侧详情面板共用的阶段行定义（01–06）
                readonly property var stageSlots: ["dataset", "asr", "format", "training", "audition", "production"]

                Component.onCompleted: workspace.rebuildTable()
                Connections {
                    target: Shell.client
                    function onRecentLoaded() { workspace.rebuildTable() }
                    function onRecentCompletionChanged() { workspace.rebuildTable() }
                    function onOpenedCompletionChanged() { workspace.rebuildTable() }
                }
                Connections {
                    target: I18n
                    function onLanguageChanged() { workspace.rebuildTable() }
                }
                Connections {
                    target: workspace
                    function onVisibleRowsChanged() { projectListView.syncCurrent() }
                    function onSelectedRowChanged() { projectListView.syncCurrent() }
                }

                Item {
                    id: listMain
                    anchors.fill: parent
                    anchors.leftMargin: 28
                    anchors.rightMargin: 28
                    anchors.topMargin: 20

                    // —— 页头：h1(19/700) + 「N 个」徽标 + 导入项目… / 新建项目 ——
                    Item {
                        id: listHeader
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        height: 44
                        RowLayout {
                            anchors.fill: parent
                            anchors.bottomMargin: 14
                            spacing: 12
                            Text {
                                Layout.alignment: Qt.AlignVCenter
                                text: I18n.text("project.workspace.projects")
                                textFormat: Text.PlainText
                                color: Shell.theme.text
                                font.pixelSize: 19
                                font.weight: Font.Bold
                            }
                            Rectangle {
                                Layout.alignment: Qt.AlignVCenter
                                implicitWidth: countRow.implicitWidth + 16
                                implicitHeight: 20
                                radius: 10
                                color: Shell.theme.surfaceAlt
                                border.width: 1
                                border.color: Shell.theme.border
                                Row {
                                    id: countRow
                                    anchors.centerIn: parent
                                    spacing: 4
                                    Rectangle {
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: 5
                                        height: 5
                                        radius: 2.5
                                        color: Shell.theme.textDisabled
                                    }
                                    Text {
                                        text: I18n.text("status.count", {count: workspace.tableRows.length})
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 11
                                        font.weight: 600
                                    }
                                }
                            }
                            Item { Layout.fillWidth: true }
                            WBtn {
                                Layout.alignment: Qt.AlignVCenter
                                label: I18n.text("project.workspace.import")
                                onActivated: openProjectDialog.open()
                            }
                            WBtn {
                                Layout.alignment: Qt.AlignVCenter
                                primary: true
                                label: I18n.text("home.create")
                                enabled: Shell.client.state === "ready" && !Shell.client.busy
                                onActivated: Shell.beginWorkspaceProject(workspace.workflowForNewProject)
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

                    // 工具条：分类 chips + 搜索 + 排序
                    Item {
                        id: listToolbar
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: listHeader.bottom
                        height: 50
                        RowLayout {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            height: 26
                            spacing: 8
                            Repeater {
                                model: [
                                    {label: I18n.text("production.audio_status.all"),
                                     count: workspace.filterCounts.all},
                                    {label: I18n.text("category.land"),
                                     count: workspace.filterCounts.land},
                                    {label: I18n.text("category.air"),
                                     count: workspace.filterCounts.air},
                                    {label: I18n.text("nav.tools"),
                                     count: workspace.filterCounts.tools}
                                ]
                                delegate: WChip {
                                    required property var modelData
                                    required property int index
                                    label: modelData.label
                                    countText: String(modelData.count)
                                    on: workspace.activeFilter === index
                                    onActivated: {
                                        workspace.activeFilter = index
                                        workspace.applyFilter()
                                    }
                                }
                            }
                            Item { Layout.fillWidth: true }
                            // 搜索框
                            Rectangle {
                                Layout.alignment: Qt.AlignVCenter
                                implicitWidth: 232
                                implicitHeight: 26
                                radius: 7
                                color: Shell.theme.surface
                                border.width: 1
                                border.color: Shell.theme.borderStrong
                                Row {
                                    anchors.fill: parent
                                    anchors.leftMargin: 9
                                    anchors.rightMargin: 9
                                    spacing: 6
                                    Text {
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: "⌕"
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                    }
                                    TextField {
                                        id: searchField
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: 178
                                        height: 24
                                        padding: 0
                                        leftPadding: 0
                                        font.pixelSize: 12
                                        color: Shell.theme.text
                                        placeholderText: I18n.text("project.workspace.search_hint")
                                        placeholderTextColor: Shell.theme.textDisabled
                                        background: Item {}
                                        onTextEdited: {
                                            workspace.searchText = text
                                            workspace.applyFilter()
                                        }
                                    }
                                }
                            }
                            WChip {
                                Layout.alignment: Qt.AlignVCenter
                                label: I18n.text("project.workspace.sort_recent")
                            }
                        }
                    }

                    // —— 主体：表格（flex）+ 详情（334px，gap 12） ——
                    Item {
                        id: listBody
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: listToolbar.bottom
                        anchors.bottom: parent.bottom
                        anchors.bottomMargin: 14

                        Rectangle {
                            id: projectTableList
                            objectName: "workspaceProjectTable"
                            readonly property Item view: projectListView
                            width: parent.width - 334 - 12
                            height: parent.height
                            radius: 12
                            color: Shell.theme.surface
                            border.width: 1
                            border.color: Shell.theme.border
                            clip: true

                            // 表头：32px、surface-2 底、10px 大写字距 .06em
                            Rectangle {
                                id: tableHeader
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.top: parent.top
                                height: 32
                                color: Shell.theme.surfaceAlt
                                Rectangle {
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.bottom: parent.bottom
                                    height: 1
                                    color: Shell.theme.border
                                }
                                Row {
                                    anchors.fill: parent
                                    anchors.leftMargin: 16
                                    anchors.rightMargin: 16
                                    spacing: 10
                                    Text {
                                        width: Math.max(0, tableHeader.width - 32
                                                        - (74 + 64 + 150 + 92 + 96) - 5 * 10)
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: I18n.text("project.workspace.table.project")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        font.letterSpacing: 0.6
                                    }
                                    Text {
                                        width: 74
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: I18n.text("project.workspace.category")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        font.letterSpacing: 0.6
                                    }
                                    Text {
                                        width: 64
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: I18n.text("flow.field.language")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        font.letterSpacing: 0.6
                                    }
                                    Text {
                                        width: 150
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: I18n.text("project.workspace.canvas.progress")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        font.letterSpacing: 0.6
                                    }
                                    Text {
                                        width: 92
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: I18n.text("project.workspace.speakers")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        font.letterSpacing: 0.6
                                    }
                                    Text {
                                        width: 96
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: I18n.text("project.workspace.table.last_opened")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        font.letterSpacing: 0.6
                                    }
                                }
                            }

                            ListView {
                                id: projectListView
                                // 既有走查断言锚点（recentcompletioncontext 断言该对象存在）
                                objectName: "workspaceRecentList"
                                // 选中/过滤变化后把键盘当前行同步到选择（保持可见）
                                function syncCurrent() {
                                    currentIndex = workspace.selectedRow
                                    if (workspace.selectedRow >= 0 && workspace.selectedRow < count)
                                        positionViewAtIndex(workspace.selectedRow, ListView.Contain)
                                }
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.top: tableHeader.bottom
                                anchors.bottom: parent.bottom
                                clip: true
                                model: workspace.visibleRows
                                activeFocusOnTab: true
                                boundsBehavior: Flickable.StopAtBounds
                                ScrollBar.vertical: VScrollBar {
                                    hoverEnabled: true
                                    policy: ScrollBar.AsNeeded
                                }
                                Keys.onPressed: function(event) {
                                    if (event.key === Qt.Key_Down) {
                                        workspace.selectRow(Math.min(
                                            workspace.selectedRow + 1, workspace.visibleRows.length - 1))
                                        event.accepted = true
                                    } else if (event.key === Qt.Key_Up) {
                                        workspace.selectRow(Math.max(workspace.selectedRow - 1, 0))
                                        event.accepted = true
                                    } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                                        workspace.openSelected()
                                        event.accepted = true
                                    } else if (event.key === Qt.Key_Menu) {
                                        workspace.openRowMenu(workspace.selectedRow)
                                        event.accepted = true
                                    }
                                }
                                delegate: Item {
                                    id: tableRow
                                    required property int index
                                    required property var modelData
                                    readonly property bool selected: index === workspace.selectedRow
                                    readonly property bool hovered: rowHover.hovered
                                    readonly property string categoryCode: workspace.categoryCode(modelData)
                                    width: ListView.view ? ListView.view.width : 0
                                    height: 56
                                    HoverHandler { id: rowHover }
                                    Accessible.role: Accessible.Button
                                    Accessible.name: modelData.name
                                    Accessible.selected: tableRow.selected

                                    Rectangle {
                                        anchors.fill: parent
                                        color: tableRow.selected
                                               ? Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g,
                                                         Shell.theme.accent.b, 0.10)
                                               : tableRow.hovered ? Shell.theme.hover : "transparent"
                                    }
                                    // 选中态左侧 2px 橙条（.trow.on box-shadow inset 2px 0）
                                    Rectangle {
                                        visible: tableRow.selected
                                        anchors.left: parent.left
                                        anchors.top: parent.top
                                        anchors.bottom: parent.bottom
                                        width: 2
                                        color: Shell.theme.accent
                                    }
                                    Rectangle {
                                        anchors.left: parent.left
                                        anchors.right: parent.right
                                        anchors.bottom: parent.bottom
                                        height: 1
                                        color: Shell.theme.border
                                    }
                                    Row {
                                        anchors.fill: parent
                                        anchors.leftMargin: 16
                                        anchors.rightMargin: 16
                                        spacing: 10
                                        // 项目名 + 路径
                                        Item {
                                            width: Math.max(0, tableRow.width - 32
                                                            - (74 + 64 + 150 + 92 + 96) - 5 * 10)
                                            height: parent.height
                                            Column {
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: parent.width
                                                spacing: 2
                                                Text {
                                                    width: parent.width
                                                    text: tableRow.modelData.name
                                                    textFormat: Text.PlainText
                                                    color: tableRow.modelData.available
                                                           ? Shell.theme.text : Shell.theme.textDisabled
                                                    font.pixelSize: 13
                                                    font.weight: Font.Bold
                                                    elide: Text.ElideRight
                                                }
                                                Text {
                                                    width: parent.width
                                                    text: tableRow.modelData.path
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 11
                                                    font.family: "Consolas"
                                                    elide: Text.ElideRight
                                                }
                                            }
                                        }
                                        // 类别徽标（空战蓝 / 陆战琥珀 / 工具绿）
                                        Item {
                                            width: 74
                                            height: parent.height
                                            Rectangle {
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: categoryLabel.implicitWidth + 14
                                                height: 18
                                                radius: 4
                                                color: tableRow.modelData.workflow === "tools" ? "#f6faf7"
                                                     : tableRow.modelData.category === "air" ? "#f5f9fd"
                                                     : tableRow.modelData.category === "land" ? "#fffdf5"
                                                     : Shell.theme.surfaceAlt
                                                border.width: 1
                                                border.color: tableRow.modelData.workflow === "tools" ? "#cfe2d3"
                                                            : tableRow.modelData.category === "air" ? "#c9d8ea"
                                                            : tableRow.modelData.category === "land" ? "#e8cf9a"
                                                            : Shell.theme.border
                                                Text {
                                                    id: categoryLabel
                                                    anchors.centerIn: parent
                                                    text: tableRow.categoryCode
                                                    textFormat: Text.PlainText
                                                    color: tableRow.modelData.workflow === "tools" ? Shell.theme.success
                                                         : tableRow.modelData.category === "air" ? "#3b6fb5"
                                                         : tableRow.modelData.category === "land" ? "#8a6216"
                                                         : Shell.theme.textSecondary
                                                    font.pixelSize: 9
                                                    font.weight: Font.Bold
                                                    font.family: "Consolas"
                                                    font.letterSpacing: 0.9
                                                }
                                            }
                                        }
                                        // 语言
                                        Item {
                                            width: 64
                                            height: parent.height
                                            Text {
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: workspace.languageLabel(tableRow.modelData.language)
                                                textFormat: Text.PlainText
                                                color: Shell.theme.text
                                                font.pixelSize: 11
                                                elide: Text.ElideRight
                                                width: parent.width
                                            }
                                        }
                                        // 进度条 + 分数（4px 条，mono 9.5）
                                        Item {
                                            width: 150
                                            height: parent.height
                                            Column {
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: parent.width
                                                spacing: 4
                                                Rectangle {
                                                    width: parent.width
                                                    height: 4
                                                    radius: 2
                                                    color: Shell.theme.surfaceAlt
                                                    Rectangle {
                                                        width: parent.width * Math.max(0, Math.min(1,
                                                            tableRow.modelData.completionTotal > 0
                                                            ? tableRow.modelData.completionDone
                                                              / tableRow.modelData.completionTotal : 0))
                                                        height: parent.height
                                                        radius: 2
                                                        color: Shell.theme.accent
                                                    }
                                                }
                                                Text {
                                                    text: tableRow.modelData.completionTotal > 0
                                                          ? workspace.progressText(
                                                                tableRow.modelData.completionDone,
                                                                tableRow.modelData.completionTotal)
                                                          : tableRow.modelData.completionText
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 11
                                                    font.family: "Consolas"
                                                    elide: Text.ElideRight
                                                    width: parent.width
                                                }
                                            }
                                        }
                                        // 说话人
                                        Item {
                                            width: 92
                                            height: parent.height
                                            Text {
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: tableRow.modelData.speakers > 0
                                                      ? String(tableRow.modelData.speakers) : "—"
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textSecondary
                                                font.pixelSize: 11
                                            }
                                        }
                                        // 最近打开（mono 10）
                                        Item {
                                            width: 96
                                            height: parent.height
                                            Text {
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: parent.width
                                                text: tableRow.modelData.lastOpenedLabel !== ""
                                                      ? tableRow.modelData.lastOpenedLabel : "—"
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textDisabled
                                                font.pixelSize: 11
                                                font.family: "Consolas"
                                                elide: Text.ElideRight
                                            }
                                        }
                                    }
                                    MouseArea {
                                        anchors.fill: parent
                                        acceptedButtons: Qt.LeftButton | Qt.RightButton
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: function(mouse) {
                                            projectListView.forceActiveFocus()
                                            if (mouse.button === Qt.RightButton) {
                                                workspace.selectRow(tableRow.index)
                                                workspace.openRowMenu(tableRow.index)
                                            } else {
                                                workspace.selectRow(tableRow.index)
                                            }
                                        }
                                        onDoubleClicked: {
                                            if (mouse.button === Qt.LeftButton)
                                                workspace.openRow(tableRow.index)
                                        }
                                    }
                                }
                            }

                            // 空态
                            FxEmptyState {
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.top: tableHeader.bottom
                                anchors.bottom: parent.bottom
                                anchors.margins: 16
                                visible: workspace.visibleRows.length === 0
                                text: workspace.tableRows.length === 0
                                      ? I18n.text("project.workspace.empty")
                                      : I18n.text("project.workspace.no_match")
                                WBtn {
                                    primary: true
                                    label: I18n.text("home.create")
                                    enabled: Shell.client.state === "ready" && !Shell.client.busy
                                    onActivated: Shell.beginWorkspaceProject(workspace.workflowForNewProject)
                                }
                            }
                        }

                        // —— 右侧详情面板（334px）：封面降级取消，名称/路径/阶段/最近 + 主操作 ——
                        Rectangle {
                            id: detailPanel
                            objectName: "workspaceProjectDetail"
                            x: projectTableList.width + 12
                            width: 334
                            height: parent.height
                            radius: 12
                            color: Shell.theme.surface
                            border.width: 1
                            border.color: Shell.theme.border
                            clip: true

                            readonly property var entry: workspace.selectedEntry
                            readonly property bool hasEntry: entry.path !== undefined

                            Item {
                                id: detailHeader
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.top: parent.top
                                height: 67
                                Column {
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    anchors.leftMargin: 15
                                    anchors.rightMargin: 15
                                    anchors.topMargin: 13
                                    spacing: 7
                                    Text {
                                        width: parent.width
                                        text: detailPanel.hasEntry ? detailPanel.entry.name : "—"
                                        textFormat: Text.PlainText
                                        color: Shell.theme.text
                                        font.pixelSize: 15
                                        font.weight: Font.Bold
                                        elide: Text.ElideRight
                                    }
                                    Row {
                                        spacing: 6
                                        Rectangle {
                                            width: detailCode.implicitWidth + 14
                                            height: 18
                                            radius: 4
                                            visible: detailPanel.hasEntry
                                            color: detailPanel.hasEntry && detailPanel.entry.workflow === "tools" ? "#f6faf7"
                                                 : detailPanel.hasEntry && detailPanel.entry.category === "air" ? "#f5f9fd"
                                                 : "#fffdf5"
                                            border.width: 1
                                            border.color: detailPanel.hasEntry && detailPanel.entry.workflow === "tools" ? "#cfe2d3"
                                                        : detailPanel.hasEntry && detailPanel.entry.category === "air" ? "#c9d8ea"
                                                        : "#e8cf9a"
                                            Text {
                                                id: detailCode
                                                anchors.centerIn: parent
                                                text: detailPanel.hasEntry ? workspace.categoryCode(detailPanel.entry) : ""
                                                textFormat: Text.PlainText
                                                color: detailPanel.hasEntry && detailPanel.entry.workflow === "tools" ? Shell.theme.success
                                                     : detailPanel.hasEntry && detailPanel.entry.category === "air" ? "#3b6fb5" : "#8a6216"
                                                font.pixelSize: 9
                                                font.weight: Font.Bold
                                                font.family: "Consolas"
                                                font.letterSpacing: 0.9
                                            }
                                        }
                                        WBadge {
                                            visible: detailPanel.hasEntry
                                            label: workspace.statusText(detailPanel.hasEntry
                                                                        ? detailPanel.entry.statusKind : "")
                                            kind: detailPanel.hasEntry && detailPanel.entry.statusKind === "done" ? "done"
                                                : detailPanel.hasEntry && detailPanel.entry.statusKind === "active" ? "on"
                                                : detailPanel.hasEntry && detailPanel.entry.statusKind === "issue" ? "bad" : ""
                                        }
                                        WBadge {
                                            visible: detailPanel.hasEntry
                                            label: detailPanel.hasEntry
                                                   ? workspace.languageLabel(detailPanel.entry.language) : ""
                                        }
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

                            Item {
                                id: detailBody
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.top: detailHeader.bottom
                                anchors.bottom: detailFooter.top
                                clip: true
                                Column {
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    anchors.leftMargin: 15
                                    anchors.rightMargin: 15
                                    anchors.topMargin: 12
                                    spacing: 9

                                    Text {
                                        text: I18n.text("project.workspace.table.project")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        font.letterSpacing: 1.0
                                    }
                                    Repeater {
                                        model: [
                                            {label: I18n.text("project.workspace.path"), value: "path"},
                                            {label: I18n.text("project.workspace.created_at"), value: "createdAtLabel"},
                                            {label: I18n.text("project.workspace.slots"), value: "slotText"},
                                            {label: I18n.text("project.workspace.speakers"), value: "speakerText"}
                                        ]
                                        delegate: Item {
                                            required property var modelData
                                            width: detailBody.width - 30
                                            height: 16
                                            Text {
                                                anchors.left: parent.left
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: modelData.label
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textSecondary
                                                font.pixelSize: 11
                                            }
                                            Text {
                                                anchors.right: parent.right
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: Math.max(0, parent.width - 70)
                                                horizontalAlignment: Text.AlignRight
                                                text: detailPanel.hasEntry
                                                      ? String(workspace.detailValue(detailPanel.entry,
                                                                                    modelData.value)) : "—"
                                                textFormat: Text.PlainText
                                                color: Shell.theme.text
                                                font.pixelSize: 11
                                                font.family: "Consolas"
                                                elide: Text.ElideMiddle
                                            }
                                        }
                                    }

                                    Item { width: 1; height: 3 }
                                    Text {
                                        text: I18n.text("project.workspace.stages")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        font.letterSpacing: 1.0
                                    }
                                    Column {
                                        width: parent.width
                                        spacing: 5
                                        Repeater {
                                            model: projectListPage.stageSlots
                                            delegate: Row {
                                                required property string modelData
                                                required property int index
                                                readonly property var info: workspace.detailStageInfo(modelData)
                                                width: detailBody.width - 30
                                                height: 20
                                                spacing: 8
                                                Text {
                                                    width: 16
                                                    anchors.verticalCenter: parent.verticalCenter
                                                    text: index < 9 ? "0" + (index + 1) : String(index + 1)
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 9
                                                    font.family: "Consolas"
                                                }
                                                Text {
                                                    width: Math.max(0, parent.width - 16 - 8 - 74 - 8)
                                                    anchors.verticalCenter: parent.verticalCenter
                                                    text: I18n.text("project.workspace.canvas.station." + modelData)
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textSecondary
                                                    font.pixelSize: 11
                                                    elide: Text.ElideRight
                                                }
                                                WBadge {
                                                    anchors.verticalCenter: parent.verticalCenter
                                                    objectName: "projectStage_" + modelData
                                                    label: !info ? "—" : info.exportsOnly && !info.count
                                                           ? qsTr("已导出 0") : workspace.stageBadgeText(info)
                                                    kind: info ? workspace.stageBadgeKind(info) : ""
                                                }
                                            }
                                        }
                                    }

                                    Item { width: 1; height: 3 }
                                    Text {
                                        text: I18n.text("project.workspace.recent")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        font.letterSpacing: 1.0
                                    }
                                    Item {
                                        width: parent.width
                                        height: 16
                                        Text {
                                            anchors.left: parent.left
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: I18n.text("project.workspace.table.last_opened")
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: 11
                                        }
                                        Text {
                                            anchors.right: parent.right
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: detailPanel.hasEntry && detailPanel.entry.lastOpenedLabel !== ""
                                                  ? detailPanel.entry.lastOpenedLabel : "—"
                                            textFormat: Text.PlainText
                                            color: Shell.theme.text
                                            font.pixelSize: 11
                                            font.family: "Consolas"
                                        }
                                    }
                                }
                            }

                            Item {
                                id: detailFooter
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.bottom: parent.bottom
                                height: 55
                                Rectangle {
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    height: 1
                                    color: Shell.theme.border
                                }
                                Row {
                                    anchors.fill: parent
                                    anchors.margins: 12
                                    spacing: 8
                                    WBtn {
                                        width: (parent.width - 8) / 2
                                        height: 30
                                        label: I18n.text("project.workspace.show_in_folder")
                                        enabled: detailPanel.hasEntry
                                        onActivated: Shell.openLocalPath(detailPanel.entry.path)
                                    }
                                    WBtn {
                                        width: (parent.width - 8) / 2
                                        height: 30
                                        primary: true
                                        label: I18n.text("project.workspace.open")
                                        enabled: detailPanel.hasEntry && detailPanel.entry.available
                                                 && Shell.client.canOpen && !Shell.client.busy
                                        onActivated: workspace.openSelected()
                                    }
                                }
                            }
                        }
                    }
                }
            }
            // 项目概览 · 单套
            Loader {
                id: overviewLoader
                anchors.fill: parent
                active: workspace.overviewVisible && workspace.toolsWorkflow
                visible: active
                onLoaded: {
                    if (workspace.overviewVisible && workspace.shutterActive)
                        workspace.revealFocus = item.continueButton
                }
                sourceComponent: Component {
                  ScrollView {
                id: overviewScroll
                objectName: "workspaceOverviewScroll"
                property alias continueButton: overviewContinue
                anchors.fill: parent
                contentWidth: availableWidth
                contentHeight: Math.max(availableHeight, overviewColumn.implicitHeight)
                clip: true
                leftPadding: 28
                rightPadding: 28
                topPadding: 20
                bottomPadding: 14
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ScrollBar.vertical: VScrollBar { hoverEnabled: true; policy: ScrollBar.AsNeeded }
                ColumnLayout {
                    id: overviewColumn
                    width: overviewScroll.availableWidth
                    spacing: 0

                    // ① 页头：PROJECT WORKSPACE / 项目名 / 徽标 + 右侧动作
                    Item {
                        id: overviewHeader
                        Layout.fillWidth: true
                        Layout.preferredHeight: 88
                        Column {
                            anchors.left: parent.left
                            anchors.bottom: parent.bottom
                            anchors.bottomMargin: 13
                            spacing: 0
                            Text {
                                text: "PROJECT WORKSPACE"
                                textFormat: Text.PlainText
                                color: Shell.theme.accent
                                font.pixelSize: 10
                                font.weight: Font.Bold
                                font.letterSpacing: 1.6
                            }
                            Item { width: 1; height: 3 }
                            Text {
                                text: Shell.client.openedName !== "" ? Shell.client.openedName : "—"
                                textFormat: Text.PlainText
                                color: Shell.theme.text
                                font.pixelSize: 20
                                font.weight: Font.Bold
                            }
                            Item { width: 1; height: 6 }
                            Row {
                                spacing: 6
                                WBadge {
                                    kind: workspace.openedStatusKind === "done" ? "done"
                                        : workspace.openedStatusKind === "active" ? "on" : ""
                                    label: workspace.statusText(workspace.openedStatusKind)
                                }
                                WBadge {
                                    label: Shell.client.openedWorkflow === "tools"
                                           ? I18n.text("nav.tools")
                                           : I18n.text(Shell.client.openedCategory === "air"
                                                       ? "category.air" : "category.land")
                                }
                                WBadge { label: workspace.languageLabel(Shell.client.openedLanguage) }
                                WBadge {
                                    label: I18n.text("project.workspace.speakers_count",
                                                     {count: workspace.speakerRowCount})
                                }
                            }
                        }
                        RowLayout {
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            anchors.bottomMargin: 13
                            spacing: 8
                            // 既有「泳道 / 单套」切换保留
                            FxSegmented {
                                visible: false
                                Layout.alignment: Qt.AlignVCenter
                                labels: [I18n.text("project.workspace.canvas.lane"),
                                         I18n.text("project.workspace.canvas.single")]
                                currentIndex: workspace.overviewMode
                                onActivated: function(index) { workspace.overviewMode = index }
                            }
                            WBtn {
                                Layout.alignment: Qt.AlignVCenter
                                label: I18n.text("home.recent")
                                onActivated: Shell.showRecentProjects()
                            }
                            WBtn {
                                Layout.alignment: Qt.AlignVCenter
                                label: I18n.text("project.workspace.project_settings")
                                onActivated: projectSettingsPopup.open()
                            }
                            WBtn {
                                id: overviewContinue
                                objectName: "workspaceContinueProject"
                                Layout.alignment: Qt.AlignVCenter
                                primary: true
                                label: I18n.text("project.workspace.continue_workflow")
                                enabled: Shell.client.canOpen && !Shell.client.busy
                                         && (workspace.toolsWorkflow || !Shell.projectTtsPending)
                                onActivated: Shell.continueOpenedProject()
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

                    // 左栏 + 右栏 372px，栏距 12
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.topMargin: 14
                        Layout.preferredHeight: Math.max(
                            overviewScroll.availableHeight - 88 - 14 - 14, 560)
                        spacing: 12

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            spacing: 12

                            // ② 阻塞：服务端只读派生的真实阻塞项（最多 3 条 + 溢出）
                            WCard {
                                id: blockerCard
                                objectName: "workspaceBlockersCard"
                                title: I18n.text("project.workspace.blockers")
                                countText: workspace.blockersKnown
                                           ? I18n.text("project.workspace.blockers_count",
                                                       {count: workspace.blockerRows.length})
                                           : "—"
                                rightText: I18n.text("project.workspace.blockers_sorted")
                                headerHeight: 44
                                Layout.fillWidth: true
                                Layout.preferredHeight: implicitHeight
                                implicitHeight: workspace.blockerCardHeight
                                clip: true
                                Behavior on implicitHeight {
                                    enabled: Shell.theme.animationsEnabled
                                    NumberAnimation {
                                        duration: workspace.blockerGrowing ? 260 : 200
                                        easing.type: Easing.OutCubic
                                    }
                                }
                                // 空态：绿「无阻塞」（投影可用）/ 灰「—」（投影不可判定）
                                Item {
                                    anchors.fill: parent
                                    visible: workspace.blockerRows.length === 0
                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.margins: 15
                                        spacing: 11
                                        Rectangle {
                                            Layout.alignment: Qt.AlignVCenter
                                            Layout.preferredWidth: 34
                                            Layout.preferredHeight: 34
                                            radius: 17
                                            color: workspace.blockersKnown ? "#eef5ef"
                                                                            : Shell.theme.surfaceAlt
                                            border.width: 1
                                            border.color: workspace.blockersKnown ? "#cfe2d3"
                                                                                  : Shell.theme.border
                                            Text {
                                                anchors.centerIn: parent
                                                text: workspace.blockersKnown ? "✓" : "—"
                                                textFormat: Text.PlainText
                                                color: workspace.blockersKnown
                                                       ? Shell.theme.success : Shell.theme.textSecondary
                                                font.pixelSize: 16
                                                font.weight: Font.Bold
                                            }
                                        }
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            Layout.alignment: Qt.AlignVCenter
                                            spacing: 2
                                            Text {
                                                Layout.fillWidth: true
                                                text: workspace.blockersKnown
                                                      ? I18n.text("project.workspace.blockers_clear")
                                                      : I18n.text("project.workspace.blockers_none")
                                                textFormat: Text.PlainText
                                                color: Shell.theme.text
                                                font.pixelSize: 14
                                                font.weight: Font.DemiBold
                                            }
                                            Text {
                                                Layout.fillWidth: true
                                                text: workspace.blockersKnown
                                                      ? I18n.text("project.workspace.blockers_clear_hint")
                                                      : I18n.text("project.workspace.blockers_pending")
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textDisabled
                                                font.pixelSize: 11
                                                font.family: "Consolas"
                                                elide: Text.ElideRight
                                            }
                                        }
                                        WBadge {
                                            Layout.alignment: Qt.AlignVCenter
                                            kind: workspace.blockersKnown ? "done" : ""
                                            label: workspace.blockersKnown
                                                   ? I18n.text("project.workspace.blockers_ok")
                                                   : I18n.text("project.workspace.canvas.status.unknown")
                                        }
                                    }
                                }
                                // 有阻塞：行高 36，最多 3 条；不滚动
                                Column {
                                    id: blockerListColumn
                                    objectName: "workspaceBlockersList"
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    anchors.topMargin: 4
                                    visible: workspace.blockerRows.length > 0
                                    Repeater {
                                        model: workspace.blockerRows.slice(0, workspace.blockerVisibleCount)
                                        delegate: Item {
                                            id: blockerRowItem
                                            required property var modelData
                                            required property int index
                                            objectName: "workspaceBlockerRow:" + modelData.key
                                            width: blockerListColumn.width
                                            height: 36
                                            opacity: 0
                                            // 行条目 40ms 错峰淡入
                                            SequentialAnimation {
                                                id: blockerRowFade
                                                PauseAnimation { duration: index * 40 }
                                                NumberAnimation {
                                                    target: blockerRowItem
                                                    property: "opacity"
                                                    from: 0
                                                    to: 1
                                                    duration: 160
                                                    easing.type: Easing.OutCubic
                                                }
                                            }
                                            Component.onCompleted: {
                                                if (Shell.theme.animationsEnabled) blockerRowFade.start()
                                                else opacity = 1
                                            }
                                            Rectangle {
                                                anchors.left: parent.left
                                                anchors.right: parent.right
                                                anchors.bottom: parent.bottom
                                                height: 1
                                                color: Shell.theme.border
                                            }
                                            RowLayout {
                                                anchors.fill: parent
                                                anchors.leftMargin: 14
                                                anchors.rightMargin: 14
                                                spacing: 9
                                                // 状态点：warn 橙 / error 红，2s 呼吸（0.55 ↔ 1）
                                                Rectangle {
                                                    Layout.alignment: Qt.AlignVCenter
                                                    Layout.preferredWidth: 6
                                                    Layout.preferredHeight: 6
                                                    radius: 3
                                                    color: workspace.blockerColor(blockerRowItem.modelData)
                                                    SequentialAnimation on opacity {
                                                        running: Shell.theme.animationsEnabled
                                                        loops: Animation.Infinite
                                                        NumberAnimation {
                                                            from: 1
                                                            to: 0.55
                                                            duration: 1000
                                                            easing.type: Easing.InOutQuad
                                                        }
                                                        NumberAnimation {
                                                            from: 0.55
                                                            to: 1
                                                            duration: 1000
                                                            easing.type: Easing.InOutQuad
                                                        }
                                                    }
                                                }
                                                Text {
                                                    Layout.preferredWidth: 20
                                                    text: blockerRowItem.modelData.stage !== undefined
                                                          ? String(blockerRowItem.modelData.stage) : ""
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 11
                                                    font.family: "Consolas"
                                                    font.weight: Font.Bold
                                                }
                                                Text {
                                                    Layout.maximumWidth: 210
                                                    text: workspace.blockerTitle(blockerRowItem.modelData)
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.text
                                                    font.pixelSize: 12
                                                    font.weight: Font.DemiBold
                                                    elide: Text.ElideRight
                                                }
                                                Text {
                                                    Layout.fillWidth: true
                                                    text: workspace.blockerDetail(blockerRowItem.modelData)
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textSecondary
                                                    font.pixelSize: 11
                                                    elide: Text.ElideRight
                                                }
                                                Text {
                                                    id: blockerAction
                                                    Layout.alignment: Qt.AlignVCenter
                                                    text: workspace.blockerActionLabel(blockerRowItem.modelData)
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.accent
                                                    font.pixelSize: 11
                                                    font.underline: blockerActionHover.hovered
                                                    HoverHandler { id: blockerActionHover }
                                                    MouseArea {
                                                        anchors.fill: parent
                                                        cursorShape: Qt.PointingHandCursor
                                                        onClicked: workspace.activateBlocker(blockerRowItem.modelData)
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                                // 超出 3 条：+N 项 ›（进入项目列表）
                                Item {
                                    objectName: "workspaceBlockerMore"
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: blockerListColumn.bottom
                                    height: 26
                                    visible: workspace.blockerOverflow > 0
                                    Text {
                                        anchors.left: parent.left
                                        anchors.leftMargin: 14
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: I18n.text("project.workspace.blocker.more",
                                                        {count: workspace.blockerOverflow}) + " ›"
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: 11
                                    }
                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: Shell.showRecentProjects()
                                    }
                                }
                            }

                            // ③ 阶段 01–06：进度条 + 状态胶囊（数据来自只读画布投影）
                            WCard {
                                objectName: "workspaceStagesCard"
                                title: I18n.text("project.workspace.stages")
                                rightText: I18n.text("project.workspace.stage_range")
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                Column {
                                    anchors.fill: parent
                                    Repeater {
                                        model: workspace.stageKeys
                                        delegate: Item {
                                            required property string modelData
                                            required property int index
                                            readonly property var info: workspace.stageInfo(modelData)
                                            width: parent ? parent.width : 0
                                            height: 34
                                            Rectangle {
                                                visible: index < 5
                                                anchors.left: parent.left
                                                anchors.right: parent.right
                                                anchors.bottom: parent.bottom
                                                height: 1
                                                color: Shell.theme.border
                                            }
                                            RowLayout {
                                                anchors.fill: parent
                                                anchors.leftMargin: 14
                                                anchors.rightMargin: 14
                                                spacing: 9
                                                Text {
                                                    Layout.preferredWidth: 18
                                                    text: index < 9 ? "0" + (index + 1) : String(index + 1)
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 9
                                                    font.family: "Consolas"
                                                    font.weight: Font.Bold
                                                }
                                                Text {
                                                    Layout.preferredWidth: 124
                                                    text: I18n.text("project.workspace.canvas.station." + modelData)
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.text
                                                    font.pixelSize: 12
                                                    font.weight: Font.DemiBold
                                                    elide: Text.ElideRight
                                                }
                                                Text {
                                                    Layout.fillWidth: true
                                                    text: workspace.stageMeta(info)
                                                    textFormat: Text.PlainText
                                                    color: Shell.theme.textDisabled
                                                    font.pixelSize: 11
                                                    font.family: "Consolas"
                                                    elide: Text.ElideRight
                                                }
                                                Rectangle {
                                                    Layout.preferredWidth: 88
                                                    Layout.preferredHeight: 4
                                                    radius: 2
                                                    color: Shell.theme.surfaceAlt
                                                    Rectangle {
                                                        width: parent.width * info.ratio
                                                        height: parent.height
                                                        radius: 2
                                                        color: info.state === "done" ? Shell.theme.success
                                                             : info.state === "active" ? Shell.theme.accent
                                                             : Shell.theme.borderStrong
                                                    }
                                                }
                                                WBadge {
                                                    Layout.alignment: Qt.AlignVCenter
                                                    label: workspace.stageBadgeText(info)
                                                    kind: workspace.stageBadgeKind(info)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                            // ⑦ 最近活动（无持久化活动记录：显示只读空态）
                            WCard {
                                id: activityCard
                                objectName: "workspaceActivityCard"
                                title: I18n.text("project.workspace.activity")
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                ColumnLayout {
                                    anchors.fill: parent
                                    anchors.margins: 14
                                    anchors.topMargin: 13
                                    spacing: 4
                                    Text {
                                        Layout.fillWidth: true
                                        text: I18n.text("project.workspace.activity_empty")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textSecondary
                                        font.pixelSize: 12
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: I18n.text("project.workspace.activity_pending")
                                        textFormat: Text.PlainText
                                        color: Shell.theme.textDisabled
                                        font.pixelSize: 11
                                    }
                                    Item { Layout.fillHeight: true }
                                }
                            }
                        }

                        ColumnLayout {
                            Layout.preferredWidth: 372
                            Layout.maximumWidth: 372
                            Layout.minimumWidth: 372
                            Layout.fillHeight: true
                            spacing: 12
                            Layout.alignment: Qt.AlignTop

                            // ④ 整体齐套：大号数字 + 分段条 + 图例（音频制作槽位）
                            WCard {
                                objectName: "workspaceCompletionCard"
                                title: I18n.text("project.workspace.completion")
                                rightText: I18n.text("nav.audio")
                                Layout.fillWidth: true
                                Layout.preferredHeight: 139
                                ColumnLayout {
                                    anchors.fill: parent
                                    anchors.margins: 13
                                    spacing: 9
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 10
                                        Text {
                                            text: workspace.fmtCount(workspace.completionDoneSlots())
                                            textFormat: Text.PlainText
                                            color: Shell.theme.text
                                            font.pixelSize: 32
                                            font.weight: Font.Bold
                                            font.family: "Consolas"
                                        }
                                        Text {
                                            Layout.alignment: Qt.AlignBottom
                                            text: "/ " + workspace.fmtCount(workspace.completionTotalSlots())
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textDisabled
                                            font.pixelSize: 12
                                            font.family: "Consolas"
                                        }
                                        Item { Layout.fillWidth: true }
                                        Text {
                                            Layout.alignment: Qt.AlignBottom
                                            text: workspace.completionPercentText()
                                            textFormat: Text.PlainText
                                            color: Shell.theme.textSecondary
                                            font.pixelSize: 12
                                            font.family: "Consolas"
                                        }
                                    }
                                    Rectangle {
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: 7
                                        radius: 4
                                        color: Shell.theme.accent
                                        Rectangle {
                                            width: parent.width * workspace.completionRatio()
                                            height: parent.height
                                            radius: 4
                                            color: Shell.theme.success
                                        }
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 11
                                        Row {
                                            spacing: 4
                                            Rectangle {
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: 7
                                                height: 7
                                                radius: 2
                                                color: Shell.theme.success
                                            }
                                            Text {
                                                text: I18n.text("land.status.completed") + " "
                                                      + workspace.fmtCount(workspace.completionDoneSlots())
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textDisabled
                                                font.pixelSize: 10
                                            }
                                        }
                                        Row {
                                            spacing: 4
                                            Rectangle {
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: 7
                                                height: 7
                                                radius: 2
                                                color: Shell.theme.accent
                                            }
                                            Text {
                                                text: I18n.text("land.status.pending") + " "
                                                      + workspace.fmtCount(workspace.completionPendingSlots())
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textDisabled
                                                font.pixelSize: 11
                                            }
                                        }
                                        Item { Layout.fillWidth: true }
                                    }
                                }
                            }

                            // ⑤ 说话人：每行占比条 + 已生成/槽位
                            WCard {
                                objectName: "workspaceSpeakersCard"
                                title: I18n.text("project.workspace.speakers")
                                rightText: workspace.speakerRowCount === 1
                                           ? I18n.text("project.workspace.per_speaker_total",
                                                       {total: workspace.fmtCount(workspace.completionTotalSlots())}) : ""
                                Layout.fillWidth: true
                                // .card-b 26 内边距 + 每行 18 + 行距 8；按真实说话人数量收高，不摆空行
                                Layout.preferredHeight: 38 + 1 + 26
                                                        + Math.max(1, workspace.speakerRowCount) * 18
                                                        + Math.max(0, workspace.speakerRowCount - 1) * 8
                                ColumnLayout {
                                    anchors.fill: parent
                                    anchors.margins: 13
                                    spacing: 8
                                    Repeater {
                                        model: workspace.speakerRowCount
                                        delegate: RowLayout {
                                            required property int index
                                            readonly property var lane: index < workspace.lanes.length
                                                                        ? workspace.lanes[index] : null
                                            readonly property var production: workspace.laneProduction(lane)
                                            Layout.fillWidth: true
                                            spacing: 8
                                            Text {
                                                Layout.preferredWidth: 64
                                                text: workspace.laneName(lane, index)
                                                textFormat: Text.PlainText
                                                color: Shell.theme.text
                                                font.pixelSize: 11
                                                font.weight: Font.DemiBold
                                                elide: Text.ElideRight
                                            }
                                            Rectangle {
                                                Layout.fillWidth: true
                                                Layout.preferredHeight: 5
                                                radius: 3
                                                color: Shell.theme.surfaceAlt
                                                Rectangle {
                                                    width: parent.width * production.ratio
                                                    height: parent.height
                                                    radius: 3
                                                    color: Shell.theme.success
                                                }
                                            }
                                            Text {
                                                Layout.preferredWidth: 78
                                                horizontalAlignment: Text.AlignRight
                                                text: production.total > 0
                                                      ? I18n.text("project.workspace.canvas.value.ratio",
                                                                  {count: workspace.fmtCount(production.count),
                                                                   total: workspace.fmtCount(production.total)})
                                                      : "—"
                                                textFormat: Text.PlainText
                                                color: Shell.theme.textDisabled
                                                font.pixelSize: 11
                                                font.family: "Consolas"
                                            }
                                        }
                                    }
                                }
                            }

                            // ⑥ 快捷：4 个入口复用既有导航（不新增能力）
                            WCard {
                                objectName: "workspaceQuickCard"
                                title: I18n.text("project.workspace.quick")
                                Layout.fillWidth: true
                                Layout.preferredHeight: 38 + 1 + 26 + 30 * 2 + 8
                                ColumnLayout {
                                    anchors.fill: parent
                                    anchors.margins: 13
                                    spacing: 8
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 8
                                        WBtn {
                                            Layout.fillWidth: true
                                            label: I18n.text("project.workspace.continue_workflow")
                                            enabled: Shell.client.canOpen && !Shell.client.busy
                                            onActivated: Shell.continueOpenedProject()
                                        }
                                        WBtn {
                                            Layout.fillWidth: true
                                            label: I18n.text("nav.audio")
                                            enabled: Shell.client.canOpen && !Shell.client.busy
                                            onActivated: Shell.showProduction()
                                        }
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 8
                                        WBtn {
                                            Layout.fillWidth: true
                                            label: I18n.text("project.workspace.canvas.station.audit")
                                            enabled: Shell.client.canOpen && !Shell.client.busy
                                            onActivated: Shell.setPage(9)
                                        }
                                        WBtn {
                                            Layout.fillWidth: true
                                            label: I18n.text("project.workspace.canvas.station.build")
                                            enabled: Shell.client.canOpen && !Shell.client.busy
                                            onActivated: Shell.setPage(11)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                  }
                }
            }
            Loader {
                id: canvasLoader
                objectName: "workspaceCanvasLoader"
                anchors.fill: parent
                active: workspace.overviewVisible && !workspace.toolsWorkflow
                visible: active
                sourceComponent: Component {
                    ColumnLayout {
                        spacing: 0
                        function showAudit() {
                            workspace.overviewMode = 1
                            Qt.callLater(workspaceAudit.focusAudit)
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 54
                            Layout.leftMargin: 20; Layout.rightMargin: 20
                            spacing: 12
                            FxButton {
                                tier: "header"
                                objectName: Shell.client.patchProject ? "patchTrainingBack" : ""
                                label: Shell.client.patchProject ? qsTr("← 语音包更新") : qsTr("← 项目管理")
                                onActivated: Shell.client.patchProject ? Shell.returnToPatch() : workspace.returnToCards()
                            }
                            Text {
                                text: I18n.text("project.workspace.overview")
                                color: Shell.theme.text
                                font.pixelSize: Shell.theme.fontSubtitle
                                font.weight: Font.DemiBold
                            }
                            Text {
                                Layout.fillWidth: true
                                text: Shell.client.openedName + "   ·   " + workspace.languageLabel(Shell.client.openedLanguage)
                                textFormat: Text.PlainText; elide: Text.ElideRight
                                color: Shell.theme.textSecondary
                                font.pixelSize: Shell.theme.fontBody
                            }
                            FxButton {
                                visible: workspace.width > 880
                                tier: "header"; label: I18n.text("home.recent")
                                onActivated: Shell.showRecentProjects()
                            }
                            FxButton {
                                tier: "header"; label: I18n.text("project.workspace.project_settings")
                                onActivated: projectSettingsPopup.open()
                            }
                            FxSegmented {
                                objectName: "workspaceCanvasToggle"
                                labels: [qsTr("工作流"), qsTr("审计")]
                                currentIndex: workspace.overviewMode
                                onActivated: function(index) { workspace.overviewMode = index }
                            }
                        }
                        WorkflowCanvas {
                            id: workflowCanvasView
                            objectName: "workspaceWorkflowCanvas"
                            visible: workspace.overviewMode === 0
                            modelEditor: workspace.modelEditor
                            Layout.fillWidth: true; Layout.fillHeight: true
                            onAuditRequested: parent.showAudit()
                        }
                        WorkspaceAudit {
                            id: workspaceAudit
                            workflow: workflowCanvasView
                            visible: workspace.overviewMode === 1
                            Layout.fillWidth: true; Layout.fillHeight: true
                        }
                    }
                }
            }
        }
    }

    // A single opaque circular curtain. Real panels switch under it; their
    // images remain in place and are never copied into the transition layer.
    Item {
        id: shutterCurtain
        anchors.fill: parent
        z: 20
        visible: workspace.shutterActive
        Keys.onPressed: function(event) { event.accepted = true }
        Keys.onReleased: function(event) { event.accepted = true }
        clip: true
        Rectangle {
            objectName: "workspaceShutterCircle"
            readonly property real radiusAtProgress: workspace.shutterRadius * workspace.shutterAmount
            x: workspace.shutterOrigin.x - radiusAtProgress
            y: workspace.shutterOrigin.y - radiusAtProgress
            width: radiusAtProgress * 2
            height: width
            radius: radiusAtProgress
            antialiasing: true
            color: Shell.theme.elevated
        }
        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.AllButtons
            preventStealing: true
            onWheel: function(event) { event.accepted = true }
        }
    }
}
