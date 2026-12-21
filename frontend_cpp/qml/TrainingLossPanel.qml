import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import Vocalis 1.0

Item {
    id: panel
    required property string modelName
    // 卡片自己已有 SoVITS / GPT 标题时，面板里的 'xxx Loss' 标题可关掉
    property bool showTitle: true
    required property var snapshot
    readonly property bool wide: width >= 640
    readonly property color secondaryLine: "#507562"
    property string metricName: ""
    property int selectedEpoch: 0
    readonly property string taskId: snapshot.task_id || ""
    onTaskIdChanged: { metricName = ""; selectedEpoch = 0 }
    readonly property bool manualMode: snapshot.mode === "manual" || snapshot.mode === "legacy"
    readonly property bool ready: snapshot.ready === true
    readonly property bool gpt: modelName === "GPT"
    readonly property var metricNames: gpt ? ["total_loss_step", "total_loss_epoch", "total_loss"].filter(
        function(name) { return (snapshot.series_names || []).indexOf(name) >= 0 }) : snapshot.series_names || []
    readonly property string selectedMetric: metricNames.indexOf(metricName) >= 0 ? metricName : metricNames[0] || ""
    readonly property var filterEpochs: snapshot.available_epochs || []
    readonly property var epochOptions: [I18n.text("training.loss.overview")].concat(
        filterEpochs.map(function(epoch) { return "Epoch " + epoch }))
    readonly property var plot: {
        const data = snapshot || {}
        const valuesByMetric = data.series || {}
        const stepsByMetric = data.series_steps || {}
        const epochsByMetric = data.series_epochs || {}
        const names = data.series_names || []
        const choice = names.indexOf(metricName) >= 0 ? metricName : names[0]
        const metrics = gpt ? metricNames : choice ? [choice] : []
        var coordinates = new Map()
        var rows = [], latest = []
        for (var name of metrics) {
            const values = valuesByMetric[name] || []
            const steps = stepsByMetric[name] || []
            const epochs = epochsByMetric[name] || []
            var points = new Map(), previousStep = -1, occurrence = 0, lastValue = null
            for (var i = 0; i < Math.min(values.length, steps.length); ++i) {
                if (manualMode && selectedEpoch > 0 && epochs[i] !== selectedEpoch) continue
                occurrence = steps[i] === previousStep ? occurrence + 1 : 0
                previousStep = steps[i]
                var key = steps[i] + ":" + occurrence
                points.set(key, values[i])
                coordinates.set(key, {key: key, step: steps[i], occurrence: occurrence, epoch: epochs[i] ?? null})
                lastValue = values[i]
            }
            if (!points.size) continue
            var label = name === "total_loss_step" ? I18n.text("training.loss.step_metric")
                      : name === "total_loss_epoch" ? I18n.text("training.loss.epoch_metric") : name
            rows.push({name: name, label: label, points: points})
            latest.push({label: label, valueText: Number(lastValue).toPrecision(9), count: points.size})
        }
        var axis = Array.from(coordinates.values()).sort(function(a, b) {
            return a.step - b.step || a.occurrence - b.occurrence
        })
        return {rows: rows.map(function(row) {
                    return {name: row.name, label: row.label, values: axis.map(function(p) {
                        return row.points.has(p.key) ? row.points.get(p.key) : null
                    })}
                }), latest: latest, steps: axis.map(function(p) { return p.step }),
                epochs: axis.map(function(p) { return p.epoch })}
    }
    readonly property int lastIndex: plot.steps.length - 1
    readonly property var latestRows: plot.latest
    implicitHeight: content.implicitHeight

    ColumnLayout {
        id: content
        width: parent.width
        spacing: 9
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Shell.theme.border }
        GridLayout {
            Layout.fillWidth: true
            columns: panel.wide ? 3 : 2
            columnSpacing: 12; rowSpacing: 7
            Text {
                visible: panel.showTitle
                Layout.row: 0; Layout.column: 0
                text: panel.modelName + " Loss"
                color: Shell.theme.text; font.pixelSize: Shell.theme.fontSubtitle
                font.weight: Font.DemiBold
            }
            Flow {
                Layout.row: panel.wide ? 0 : 1
                Layout.column: panel.wide ? 1 : 0
                Layout.columnSpan: panel.wide ? 1 : 2
                Layout.fillWidth: true
                visible: panel.ready
                spacing: 12
                Repeater {
                    model: panel.latestRows
                    delegate: Column {
                        required property var modelData
                        required property int index
                        spacing: 2
                        Text {
                            text: I18n.text("training.loss.latest") + " " + modelData.label
                            color: Shell.theme.textSecondary; font.pixelSize: 10
                        }
                        Text {
                            text: modelData.valueText
                            color: index === 0 ? Shell.theme.accent : panel.secondaryLine
                            font.pixelSize: 21; font.weight: Font.DemiBold
                        }
                    }
                }
                Column {
                    visible: panel.lastIndex >= 0
                    spacing: 3
                    Text { text: I18n.text("training.loss.latest_record"); color: Shell.theme.textSecondary; font.pixelSize: 10 }
                    Row {
                        spacing: 8
                        Text { text: "Step " + (panel.lastIndex >= 0 ? panel.plot.steps[panel.lastIndex] : ""); color: Shell.theme.text; font.pixelSize: 12 }
                        Text { visible: panel.lastIndex >= 0 && panel.plot.epochs[panel.lastIndex] !== null; text: "Epoch " + (panel.lastIndex >= 0 ? panel.plot.epochs[panel.lastIndex] : ""); color: Shell.theme.text; font.pixelSize: 12 }
                    }
                }
            }
            Rectangle {
                Layout.row: 0; Layout.column: panel.wide ? 2 : 1
                Layout.alignment: Qt.AlignRight
                implicitWidth: statusText.implicitWidth + 18
                implicitHeight: statusText.implicitHeight + 10
                radius: 12
                visible: panel.taskId !== ""
                color: panel.snapshot.active ? Shell.theme.tint : Shell.theme.surfaceAlt
                Behavior on color { enabled: Shell.theme.animationsEnabled; ColorAnimation { duration: 140 } }
                Text {
                    id: statusText
                    anchors.centerIn: parent
                    text: panel.snapshot.status ? I18n.text("training.task.status." + panel.snapshot.status) : ""
                    color: panel.snapshot.active ? Shell.theme.accentText : Shell.theme.textSecondary
                    font.pixelSize: 11
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: !panel.gpt && panel.ready || panel.manualMode && panel.filterEpochs.length > 0
            spacing: 8
            FxComboBox {
                Layout.fillWidth: true
                objectName: "trainingLossMetric"
                visible: !panel.gpt && panel.metricNames.length > 0
                model: panel.metricNames
                currentIndex: panel.metricNames.indexOf(panel.selectedMetric)
                label: panel.selectedMetric
                accessibleName: I18n.text("training.loss.metric")
                onActivated: function(index) { panel.metricName = panel.metricNames[index] }
            }
            FxComboBox {
                Layout.preferredWidth: 145
                visible: panel.manualMode
                objectName: "trainingLossEpoch"
                model: panel.epochOptions
                currentIndex: panel.filterEpochs.indexOf(panel.selectedEpoch) + 1
                label: model[currentIndex] || ""
                accessibleName: I18n.text("training.loss.epoch_filter")
                onActivated: function(index) { panel.selectedEpoch = index > 0 ? panel.filterEpochs[index - 1] : 0 }
            }
        }
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: panel.ready ? 156 : 82
            color: Shell.theme.surfaceAlt; radius: 9; border.color: Shell.theme.border
            LossChartItem {
                id: chart
                objectName: "trainingLossChart"
                anchors.fill: parent; anchors.margins: 3
                visible: panel.lastIndex >= 0
                series: panel.plot.rows
                epochs: panel.plot.epochs
                steps: panel.plot.steps
                stepAxis: true
                colors: [Shell.theme.accent, panel.secondaryLine]
                lineColor: Shell.theme.accent; fillColor: Shell.theme.accent
                textColor: Shell.theme.textSecondary; gridColor: Shell.theme.border
                axisLabel: I18n.text("training.loss.step_axis")
                sampleLabel: "Step"
                Accessible.role: Accessible.Graphic
                Accessible.name: I18n.text("training.loss.title")
                Accessible.description: hoverText
            }
            Text {
                objectName: "trainingLossPlaceholder"
                anchors.fill: parent; anchors.margins: 12
                visible: panel.lastIndex < 0
                text: panel.snapshot.error || (panel.selectedEpoch > 0 ? I18n.text("training.loss.no_epoch_samples")
                      : panel.taskId && panel.snapshot.fetched && !panel.snapshot.active
                        ? qsTr("本次任务没有可读取的 Loss 采样")
                        : panel.snapshot.placeholder || I18n.text("training.loss_empty"))
                color: Shell.theme.textSecondary; font.pixelSize: Shell.theme.fontCaption
                horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                wrapMode: Text.WordWrap
            }
        }
        Text {
            Layout.fillWidth: true
            visible: text.length > 0
            text: (panel.snapshot.log_tail || []).join("\n")
            Layout.maximumWidth: panel.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            color: Shell.theme.textSecondary
            font.family: "Consolas"; font.pixelSize: 11
            elide: Text.ElideRight
        }
        Text {
            Layout.fillWidth: true
            visible: !!panel.snapshot.missing_series && panel.snapshot.missing_series.length > 0
            text: visible ? I18n.text("training.loss.missing_columns", {columns: panel.snapshot.missing_series.join(", ")}) : ""
            color: Shell.theme.accentText; font.pixelSize: Shell.theme.fontCaption
            wrapMode: Text.WordWrap
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Flow {
                Layout.fillWidth: true
                visible: panel.ready
                spacing: 12
                Repeater {
                    model: panel.latestRows
                    delegate: Row {
                        required property var modelData
                        required property int index
                        spacing: 5
                        Rectangle { anchors.verticalCenter: parent.verticalCenter; width: 13; height: 2; color: index === 0 ? Shell.theme.accent : panel.secondaryLine }
                        Text {
                            text: modelData.label + " · " + (modelData.count === 1
                                  ? I18n.text("training.loss.one_sample") : qsTr("%1 个采样点").arg(modelData.count))
                            color: Shell.theme.textSecondary; font.pixelSize: 10
                        }
                    }
                }
            }
            Text {
                Layout.fillWidth: !panel.ready
                Layout.alignment: Qt.AlignRight
                text: (panel.snapshot.source === "TensorBoard + worker.log" ? qsTr("逐步值来自日志及 TensorBoard · ")
                       : panel.snapshot.active ? qsTr("按训练器实际采样显示 · ") : "")
                      + (panel.snapshot.active ? I18n.text("training.loss.refreshing")
                         : panel.taskId ? I18n.text("training.loss.history") : "")
                color: Shell.theme.textSecondary; font.pixelSize: 11
                wrapMode: Text.WordWrap
            }
        }
    }
}
