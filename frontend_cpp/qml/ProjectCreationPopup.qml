// Project creation follows the existing CreationWizard/ToolCreationWizard.
// The controller owns every draft field; this popup only edits and presents it.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import Vocalis 1.0

Popup {
    id: wizard
    objectName: "projectCreationPopup"
    visible: Shell.projectWizard.active || editingTts
    modal: true
    dim: true
    focus: true
    closePolicy: Popup.NoAutoClose
    anchors.centerIn: Overlay.overlay
    width: Math.min(editingTts ? 480 : toolsWorkflow ? 760 : 960, Math.max(1, Overlay.overlay.width - 36))
    readonly property int gsvHeaderHeight: 52
    readonly property int gsvStepsHeight: 55
    readonly property int gsvFooterHeight: 58
    readonly property int gsvBodyHeight: Math.max(267, (stepHeights[stepId] || 430) - 148)
    height: Math.min(editingTts ? gsvHeaderHeight + gsvFooterHeight + 32
                              + (stepLoader.item ? stepLoader.item.implicitHeight : 120)
                              + (wizardError.visible ? Math.max(20, wizardError.implicitHeight) : 0)
                     : toolsWorkflow ? (stepHeights[stepId] || 381)
                     : gsvHeaderHeight + gsvStepsHeight + gsvBodyHeight + gsvFooterHeight,
                     Math.max(1, Overlay.overlay.height - 28))
    leftPadding: toolsWorkflow ? 35 : 0
    rightPadding: toolsWorkflow ? 35 : 0
    topPadding: toolsWorkflow ? 25 : 0
    bottomPadding: toolsWorkflow ? 25 : 0

    readonly property int currentStep: Shell.projectWizard.step
    readonly property string stepId: Shell.projectWizard.stepId
    property bool editingTts: false
    readonly property bool working: editingTts ? Shell.projectTtsPending
                                  : Shell.projectWizard.loading || Shell.projectWizard.creating || Shell.projectWizard.validating
    readonly property bool toolsWorkflow: !editingTts && Shell.projectWizard.workflow === "tools"
    readonly property var stepHeights: toolsWorkflow ? ({category: 550, name: 525, language: 430})
                                      : ({category: 381, name: 505, language: 343, lyrics: 426, speakers: 590})
    readonly property var gsvStepLabels: Shell.projectWizard.stepLabels
    readonly property int gsvStepCount: gsvStepLabels.length
    readonly property int gsvStepIndex: Math.min(Shell.projectWizard.step, Math.max(0, gsvStepCount - 1))
    readonly property bool continuousMotion: !toolsWorkflow && Shell.theme.animationsEnabled
    readonly property int enterDuration: continuousMotion ? 340 : 0
    readonly property int stepDuration: continuousMotion ? 220 : 0
    property int draftGeneration: 0
    property int previousStep: 0
    property int stepDirection: 1
    property real stepReveal: 1
    property real revealOffset: 0

    function text(key, parameters) {
        return I18n.language !== "" ? I18n.text(key, parameters === undefined ? {} : parameters) : ""
    }
    function focusStep() {
        const loader = wizard.toolsWorkflow || wizard.editingTts ? stepLoader : gsvStepLoader
        if (!editingTts && wizard.visible && !wizard.working && !Shell.projectWizard.showCloseConfirm
                && loader.item) loader.item.focusDefault()
    }
    function dismiss() {
        if (editingTts) editingTts = false
        else Shell.projectWizard.requestClose()
    }
    Connections {
        target: Shell
        function onProjectPreselectionRequested() {
            wizard.editingTts = true
            if (bodyScroll.contentItem) bodyScroll.contentItem.contentY = 0
        }
    }
    Connections {
        target: Shell.client
        function onProjectOpened() { wizard.editingTts = false }
    }
    onCurrentStepChanged: {
        stepDirection = currentStep < previousStep ? -1 : 1
        previousStep = currentStep
        stepEnter.stop()
        stepReveal = continuousMotion && visible ? 0 : 1
        if (bodyScroll && bodyScroll.contentItem) bodyScroll.contentItem.contentY = 0
        Qt.callLater(wizard.focusStep)
    }
    onWorkingChanged: if (!working) Qt.callLater(wizard.focusStep)
    onOpened: Qt.callLater(wizard.focusStep)
    onVisibleChanged: {
        draftGeneration += 1
        if (!visible) {
            stepEnter.stop()
            speakerPicker.close()
            stepReveal = 1
            speakerPicker.close()
            parentDialog.close()
            lyricsDialog.close()
            projectCoverPicker.close()
            projectCoverCrop.close()
        }
    }
    onContinuousMotionChanged: {
        if (!continuousMotion) {
            stepEnter.stop()
            stepReveal = 1
            revealOffset = 0
        }
    }

    enter: Transition {
        ParallelAnimation {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: wizard.enterDuration }
            NumberAnimation {
                target: wizard
                property: "revealOffset"
                from: wizard.continuousMotion ? 10 : 0
                to: 0
                duration: wizard.enterDuration
                easing.type: Easing.BezierSpline
                easing.bezierCurve: [0.22, 0.78, 0.2, 1, 1, 1]
            }
        }
    }
    exit: Transition {
        NumberAnimation {
            property: "opacity"
            to: 0
            duration: wizard.continuousMotion ? Math.min(180, Shell.theme.durationExitDrawer) : 0
        }
    }
    NumberAnimation {
        id: stepEnter
        target: wizard
        property: "stepReveal"
        from: 0
        to: 1
        duration: wizard.stepDuration
        easing.type: Easing.BezierSpline
        easing.bezierCurve: [0.22, 0.78, 0.2, 1, 1, 1]
    }

    // ：遮罩是 #E9E5DE 纯净暖灰空台（不再把真实项目页模糊后压暗）；工具流程沿用旧遮罩
    Overlay.modal: Rectangle { color: wizard.toolsWorkflow ? "#66000000" : "#e9e5de" }

    WizardSpeakerImport { id: speakerPicker }

    background: Item {
        transform: Translate { y: wizard.revealOffset }
        Rectangle {
            visible: !wizard.toolsWorkflow
            anchors.fill: parent
            anchors.leftMargin: -22
            anchors.rightMargin: -22
            anchors.topMargin: 10
            anchors.bottomMargin: -26
            radius: 30
            color: Shell.theme.shadowColor
            opacity: 0.12
        }
        Rectangle {
            anchors.fill: parent
            color: wizard.toolsWorkflow ? "#FFFFFF" : Shell.theme.surface
            radius: wizard.toolsWorkflow ? 19 : 14
            border.width: 1
            border.color: wizard.toolsWorkflow ? Shell.theme.border : Shell.theme.border
        }
    }

    FolderDialog {
        id: parentDialog
        property int requestGeneration: -1
        title: wizard.text("project.wizard.parent.dialog")
        currentFolder: Shell.urlForPath(Shell.projectWizard.parentPath)
        onAccepted: {
            if (wizard.visible && requestGeneration === wizard.draftGeneration
                    && !Shell.projectWizard.creating) Shell.projectWizard.setParentUrl(selectedFolder)
        }
    }
    FileDialog {
        id: lyricsDialog
        property int requestGeneration: -1
        title: wizard.text("project.wizard.lyrics.dialog")
        nameFilters: [wizard.text("project.wizard.lyrics.filter")]
        onAccepted: {
            if (wizard.visible && requestGeneration === wizard.draftGeneration
                    && !wizard.toolsWorkflow && Shell.projectWizard.category === "land"
                    && !Shell.projectWizard.creating) {
                Shell.projectWizard.setLyricsMode("file")
                Shell.projectWizard.setLyricsUrl(selectedFile)
            }
        }
    }

    FileDialog {
        id: projectCoverPicker
        property int requestGeneration: -1
        title: wizard.text("project.cover.choose")
        nameFilters: ["Images (*.png *.jpg *.jpeg *.webp)"]
        onAccepted: {
            if (wizard.visible && requestGeneration === wizard.draftGeneration && !wizard.working)
                projectCoverCrop.choose(selectedFile, false)
        }
    }
    Popup {
        id: projectCoverCrop
        objectName: "projectCoverCrop"
        property url sourceUrl
        property real frameX: 0.5
        property real frameY: 0.5
        property real zoom: 1
        modal: true
        focus: true
        anchors.centerIn: Overlay.overlay
        width: Overlay.overlay ? Math.min(645, Overlay.overlay.width - 36) : 645
        height: Overlay.overlay ? Math.min(499, Overlay.overlay.height - 26) : 499
        padding: 18
        closePolicy: Popup.CloseOnEscape
        function choose(source, reuse) {
            sourceUrl = source
            frameX = reuse ? Shell.projectWizard.coverX : 0.5
            frameY = reuse ? Shell.projectWizard.coverY : 0.5
            zoom = reuse ? Shell.projectWizard.coverZoom : 1
            open()
        }
        background: Rectangle { color: Shell.theme.surface; radius: 13; border.width: 1; border.color: Shell.theme.borderStrong }
        contentItem: ColumnLayout {
            spacing: 10
            FieldLabel { text: wizard.text("project.cover.frame") }
            BodyHint { text: wizard.text("project.cover.frame_hint"); Layout.fillWidth: true }
            Item {
                id: cropArea
                objectName: "projectCoverCropArea"
                Layout.fillWidth: true
                Layout.fillHeight: true
                activeFocusOnTab: true
                clip: true
                readonly property real artWidth: cropImage.paintedWidth
                readonly property real artHeight: cropImage.paintedHeight
                readonly property real artLeft: (width - artWidth) / 2
                readonly property real artTop: (height - artHeight) / 2
                readonly property real frameWidth: Math.min(artWidth, artHeight * 16 / 10) / projectCoverCrop.zoom
                readonly property real frameHeight: frameWidth * 10 / 16
                readonly property real roomX: Math.max(0, artWidth - frameWidth)
                readonly property real roomY: Math.max(0, artHeight - frameHeight)
                readonly property real frameLeft: artLeft + roomX * projectCoverCrop.frameX
                readonly property real frameTop: artTop + roomY * projectCoverCrop.frameY
                function shift(dx, dy) {
                    if (roomX > 0) projectCoverCrop.frameX = Math.max(0, Math.min(1, projectCoverCrop.frameX + dx / roomX))
                    if (roomY > 0) projectCoverCrop.frameY = Math.max(0, Math.min(1, projectCoverCrop.frameY + dy / roomY))
                }
                Rectangle { anchors.fill: parent; color: Shell.theme.surfaceAlt; radius: 5 }
                Image {
                    id: cropImage
                    anchors.fill: parent
                    source: projectCoverCrop.visible ? projectCoverCrop.sourceUrl : ""
                    fillMode: Image.PreserveAspectFit
                    autoTransform: true
                    asynchronous: true
                    sourceSize.width: 1000
                    sourceSize.height: 1000
                }
                Item {
                    anchors.fill: parent
                    visible: cropImage.status === Image.Ready
                    Rectangle { x: cropArea.artLeft; y: cropArea.artTop; width: cropArea.artWidth; height: cropArea.frameTop - y; color: "#882b1d13" }
                    Rectangle { x: cropArea.artLeft; y: cropArea.frameTop + cropArea.frameHeight; width: cropArea.artWidth; height: cropArea.artTop + cropArea.artHeight - y; color: "#882b1d13" }
                    Rectangle { x: cropArea.artLeft; y: cropArea.frameTop; width: cropArea.frameLeft - x; height: cropArea.frameHeight; color: "#882b1d13" }
                    Rectangle { x: cropArea.frameLeft + cropArea.frameWidth; y: cropArea.frameTop; width: cropArea.artLeft + cropArea.artWidth - x; height: cropArea.frameHeight; color: "#882b1d13" }
                    Rectangle {
                        x: cropArea.frameLeft; y: cropArea.frameTop; width: cropArea.frameWidth; height: cropArea.frameHeight
                        color: "transparent"; border.width: 2; border.color: Shell.theme.accent
                        Rectangle { x: parent.width / 3; width: 1; height: parent.height; color: "#88ffffff" }
                        Rectangle { x: parent.width * 2 / 3; width: 1; height: parent.height; color: "#88ffffff" }
                        Rectangle { y: parent.height / 3; width: parent.width; height: 1; color: "#88ffffff" }
                        Rectangle { y: parent.height * 2 / 3; width: parent.width; height: 1; color: "#88ffffff" }
                    }
                }
                Text {
                    anchors.centerIn: parent
                    visible: cropImage.status === Image.Error
                    color: Shell.theme.failure
                    text: wizard.text("project.cover.read_failed")
                }
                MouseArea {
                    anchors.fill: parent
                    enabled: cropImage.status === Image.Ready
                    cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
                    property real lastX: 0
                    property real lastY: 0
                    onPressed: function(mouse) { cropArea.forceActiveFocus(); lastX = mouse.x; lastY = mouse.y }
                    onPositionChanged: function(mouse) {
                        if (pressed) cropArea.shift(mouse.x - lastX, mouse.y - lastY)
                        lastX = mouse.x; lastY = mouse.y
                    }
                }
                Keys.onLeftPressed: shift(-3, 0)
                Keys.onRightPressed: shift(3, 0)
                Keys.onUpPressed: shift(0, -3)
                Keys.onDownPressed: shift(0, 3)
            }
            RowLayout {
                BodyHint { text: wizard.text("settings.crop_zoom") }
                Slider {
                    objectName: "projectCoverZoom"
                    Layout.fillWidth: true
                    from: 1; to: 3; stepSize: 0.01
                    wheelEnabled: false
                    value: projectCoverCrop.zoom
                    onMoved: projectCoverCrop.zoom = value
                }
                FxButton {
                    label: wizard.text("project.cover.center")
                    onActivated: { projectCoverCrop.frameX = 0.5; projectCoverCrop.frameY = 0.5; projectCoverCrop.zoom = 1 }
                }
            }
            RowLayout {
                Item { Layout.fillWidth: true }
                FxButton { label: Shell.settings.labelCancel; onActivated: projectCoverCrop.close() }
                PrimaryButton {
                    objectName: "projectCoverApply"
                    enabled: cropImage.status === Image.Ready
                    label: wizard.text("project.cover.apply")
                    onActivated: {
                        Shell.projectWizard.setCover(projectCoverCrop.sourceUrl, projectCoverCrop.frameX,
                                                    projectCoverCrop.frameY, projectCoverCrop.zoom)
                        projectCoverCrop.close()
                    }
                }
            }
        }
    }

    component FieldLabel: Text {
        textFormat: Text.PlainText
        color: wizard.toolsWorkflow ? "#39342F" : Shell.theme.textDisabled
        font.pixelSize: wizard.toolsWorkflow ? 14 : 11
        font.weight: wizard.toolsWorkflow ? Font.DemiBold : Font.Normal
        wrapMode: Text.WordWrap
    }
    component BodyHint: Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        color: Shell.theme.textSecondary
        font.pixelSize: wizard.toolsWorkflow ? 12 : 12
        lineHeight: 1.6
        wrapMode: Text.WordWrap
    }
    component WizardField: FxTextField {
        id: wizardField
        implicitHeight: wizard.toolsWorkflow ? Shell.theme.controlHeight : 34
        leftPadding: 11
        rightPadding: 11
        font.pixelSize: wizard.toolsWorkflow ? Shell.theme.fontBody : 12
        background: Rectangle {
            radius: 8
            color: wizard.toolsWorkflow ? Shell.theme.surfaceAlt : Shell.theme.surface
            border.width: 1
            border.color: wizardField.activeFocus ? Shell.theme.accent
                         : wizard.toolsWorkflow ? Shell.theme.border : Shell.theme.borderStrong
        }
    }
    component WizardChoice: Rectangle {
        id: choice
        property string label
        property bool selected: false
        property bool compact: false
        signal activated()
        implicitHeight: wizard.toolsWorkflow ? (compact ? 80 : 180) : (compact ? 96 : 112)
        radius: wizard.toolsWorkflow ? 13 : 10
        color: wizard.toolsWorkflow
               ? selected ? "#FFF8F0" : choiceMouse.containsMouse ? "#FFFBF7" : "#FCFBF9"
               : selected ? Shell.theme.tint : choiceMouse.containsMouse ? Shell.theme.hover : Shell.theme.surface
        // 类别卡选中态
        border.width: wizard.toolsWorkflow ? (selected ? 2 : 1) : (selected ? 1.5 : 1)
        border.color: wizard.toolsWorkflow
                      ? selected || activeFocus ? Shell.theme.accent : choiceMouse.containsMouse ? Shell.theme.accentHover : Shell.theme.border
                      : selected || activeFocus ? Shell.theme.accent
                      : choiceMouse.containsMouse ? Shell.theme.borderStrong : Shell.theme.border
        activeFocusOnTab: true
        Accessible.role: Accessible.RadioButton
        Accessible.name: label.replace(/\s+/g, " ")
        Accessible.checkable: true
        Accessible.checked: selected
        Keys.onPressed: function(event) {
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                choice.activated()
                event.accepted = true
            }
        }
        // 选中态「已选」小 pill（叠在卡片右上角，不参与内容布局）
        Rectangle {
            visible: !wizard.toolsWorkflow && choice.selected
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.topMargin: 12
            anchors.rightMargin: 12
            implicitHeight: 18
            implicitWidth: selectedLabel.implicitWidth + 14
            radius: 9
            color: Shell.theme.tint
            border.width: 1
            border.color: Qt.tint("#ffffff", Qt.rgba(Shell.theme.accent.r, Shell.theme.accent.g, Shell.theme.accent.b, 0.55))
            Text {
                id: selectedLabel
                anchors.centerIn: parent
                text: qsTr("已选")
                textFormat: Text.PlainText
                color: Shell.theme.accentText
                font.pixelSize: 11
            }
        }
        Text {
            visible: wizard.toolsWorkflow
            anchors.fill: parent
            anchors.leftMargin: choice.compact ? 16 : 20
            anchors.rightMargin: choice.compact ? 16 : 20
            anchors.topMargin: 9
            anchors.bottomMargin: 9
            text: choice.label
            textFormat: Text.PlainText
            font.pixelSize: choice.compact ? 15 : 17
            font.bold: true
            color: wizard.toolsWorkflow ? "#35302B" : Shell.theme.text
            wrapMode: Text.WordWrap
            verticalAlignment: Text.AlignVCenter
        }
        ColumnLayout {
            visible: !wizard.toolsWorkflow
            anchors.fill: parent
            anchors.leftMargin: 16
            anchors.rightMargin: 16
            anchors.topMargin: 16
            anchors.bottomMargin: 16
            spacing: 8
            Text {
                Layout.fillWidth: true
                text: choice.label.split(String.fromCharCode(10))[0]
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: 14
                font.weight: Font.Bold
                elide: Text.ElideRight
            }
            Text {
                visible: text.length > 0
                Layout.fillWidth: true
                text: choice.label.split(String.fromCharCode(10)).slice(1).join(" ")
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: 12
                elide: Text.ElideRight
            }
        }
        MouseArea {
            id: choiceMouse
            anchors.fill: parent
            hoverEnabled: true
            enabled: choice.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: { choice.forceActiveFocus(); choice.activated() }
        }
    }

    contentItem: ColumnLayout {
        spacing: 0
        transform: Translate { y: wizard.revealOffset }
        Keys.onEscapePressed: function(event) {
            if (!Shell.projectWizard.creating) wizard.dismiss()
            event.accepted = true
        }
        // 页头： 52px（标题 + 步骤计数 + 无边框 ×）
        Item {
            visible: !wizard.toolsWorkflow
            Layout.fillWidth: true
            Layout.preferredHeight: wizard.gsvHeaderHeight
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 20
                anchors.rightMargin: 12
                spacing: 10
                Text {
                    text: wizard.editingTts ? wizard.text("project.tts.menu")
                                           : wizard.text("project.wizard.title")
                    textFormat: Text.PlainText
                    color: Shell.theme.text
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                }
                Item { Layout.fillWidth: true }
                Text {
                    visible: !wizard.editingTts
                    text: wizard.text("project.wizard.progress",
                                      {step: wizard.gsvStepIndex + 1, count: wizard.gsvStepCount})
                    textFormat: Text.PlainText
                    color: Shell.theme.textDisabled
                    font.pixelSize: 11
                    font.family: "Cascadia Mono, Consolas"
                }
                Rectangle {
                    objectName: "projectWizardClose"
                    Layout.preferredWidth: 26
                    Layout.preferredHeight: 26
                    radius: 6
                    color: closeHover.hovered ? Shell.theme.surfaceAlt : "transparent"
                    enabled: !Shell.projectWizard.creating
                    opacity: enabled ? 1 : 0.45
                    Text {
                        anchors.centerIn: parent
                        text: "×"
                        color: Shell.theme.textDisabled
                        font.pixelSize: 14
                        font.family: "Segoe UI"
                    }
                    HoverHandler { id: closeHover }
                    TapHandler { onTapped: wizard.dismiss() }
                    Accessible.role: Accessible.Button
                    Accessible.name: wizard.text("project.wizard.close")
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
        // 工具流程沿用旧页头
        RowLayout {
            visible: wizard.toolsWorkflow
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true
                text: wizard.text("project.wizard.title")
                textFormat: Text.PlainText
                color: Shell.theme.accentPressed
                font.pixelSize: 12
                font.bold: true
            }
            FxButton {
                compact: true
                label: wizard.text("project.wizard.close")
                Accessible.name: wizard.text("project.wizard.close")
                enabled: !Shell.projectWizard.creating
                onActivated: wizard.dismiss()
            }
        }
        Item { visible: wizard.toolsWorkflow; Layout.preferredHeight: 7 }
        Text {
            visible: wizard.toolsWorkflow
            Layout.fillWidth: true
            text: Shell.projectWizard.stepTitle
            textFormat: Text.PlainText
            color: "#29251F"
            font.pixelSize: 27
            font.bold: true
            wrapMode: Text.WordWrap
        }
        Item { visible: wizard.toolsWorkflow; Layout.preferredHeight: 4 }
        BodyHint {
            visible: wizard.toolsWorkflow
            text: Shell.projectWizard.stepProgress + " · " + Shell.projectWizard.stepHint
        }
        Item { visible: wizard.toolsWorkflow; Layout.preferredHeight: 20 }
        Item {
            id: progressStrip
            visible: wizard.toolsWorkflow
            Layout.fillWidth: true
            Layout.preferredHeight: wizard.toolsWorkflow ? 46 : 0
            Rectangle {
                visible: !wizard.toolsWorkflow
                anchors.fill: parent
                color: Shell.theme.surfaceAlt
            }
            readonly property real cellWidth: Math.max(0, (width - 10 * (Shell.projectWizard.stepCount - 1))
                                                       / Math.max(1, Shell.projectWizard.stepCount))
            Row {
                anchors.fill: parent
                spacing: 10
                Repeater {
                    model: Shell.projectWizard.stepLabels
                    delegate: Item {
                        id: progressCell
                        required property int index
                        required property string modelData
                        width: wizard.toolsWorkflow ? progressStrip.cellWidth : capsule.implicitWidth
                        height: progressStrip.height
                        // 稿子（61-wizard）：步骤是「编号圆 + 名称」的胶囊链，选中实心橙、其余浅底描边
                        Rectangle {
                            id: capsule
                            visible: !wizard.toolsWorkflow
                            readonly property bool active: progressCell.index === wizard.currentStep
                            implicitWidth: capsuleRow.implicitWidth + 20
                            height: 30
                            radius: Shell.theme.radiusPill
                            color: active ? Shell.theme.accent : Shell.theme.surface
                            border.width: 1
                            border.color: active ? Shell.theme.accent : Shell.theme.border
                            RowLayout {
                                id: capsuleRow
                                anchors.centerIn: parent
                                spacing: 7
                                Rectangle {
                                    implicitWidth: 18
                                    implicitHeight: 18
                                    radius: 9
                                    color: capsule.active ? Shell.theme.onAccent : Shell.theme.surfaceAlt
                                    Text {
                                        anchors.centerIn: parent
                                        text: progressCell.index + 1
                                        color: capsule.active ? Shell.theme.accent : Shell.theme.textSecondary
                                        font.pixelSize: 10
                                        font.weight: Font.DemiBold
                                    }
                                }
                                Text {
                                    text: progressCell.modelData
                                    textFormat: Text.PlainText
                                    color: capsule.active ? Shell.theme.onAccent : Shell.theme.textSecondary
                                    font.pixelSize: Shell.theme.fontCaption
                                    font.weight: capsule.active ? Font.DemiBold : Font.Normal
                                }
                            }
                        }
                        Text {
                            visible: wizard.toolsWorkflow
                            anchors.left: parent.left
                            anchors.right: parent.right
                            height: 27
                            text: progressCell.modelData
                            textFormat: Text.PlainText
                            color: wizard.toolsWorkflow
                                   ? progressCell.index > wizard.currentStep ? "#8E857C" : Shell.theme.accentPressed
                                   : progressCell.index === wizard.currentStep ? Shell.theme.accentText : Shell.theme.textSecondary
                            font.weight: !wizard.toolsWorkflow && progressCell.index === wizard.currentStep ? Font.DemiBold : Font.Normal
                            font.pixelSize: 12
                            horizontalAlignment: wizard.toolsWorkflow ? Text.AlignLeft : Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                            elide: Text.ElideRight
                        }
                        Rectangle {
                            y: 34; width: parent.width; height: 5; radius: 2.5
                            visible: wizard.toolsWorkflow
                            color: Shell.theme.border
                        }
                        Rectangle {
                            y: 34; width: parent.width; height: 5; radius: 2.5
                            color: wizard.toolsWorkflow ? Shell.theme.accentHover : Shell.theme.accent
                            opacity: wizard.toolsWorkflow ? 1 : 0.3
                            visible: wizard.toolsWorkflow && progressCell.index < wizard.currentStep
                        }
                        Rectangle {
                            y: 34; width: parent.width; height: 5; radius: 2.5
                            color: Shell.theme.accent
                            visible: wizard.toolsWorkflow && progressCell.index === wizard.currentStep
                        }
                    }
                }
            }
            Rectangle {
                objectName: "projectWizardStepIndicator"
                // 胶囊链自带选中态，不再画移动下划线
                visible: false
                x: wizard.currentStep * (progressStrip.cellWidth + 10)
                y: progressStrip.height - 2
                width: progressStrip.cellWidth
                height: 2
                color: Shell.theme.accent
                Behavior on x {
                    enabled: wizard.continuousMotion && wizard.visible
                    NumberAnimation {
                        duration: wizard.stepDuration
                        easing.type: Easing.BezierSpline
                        easing.bezierCurve: [0.22, 0.78, 0.2, 1, 1, 1]
                    }
                }
            }
        }
        // 步骤条：28px 胶囊等距链（选中实心橙 / 完成绿 / 未开始浅底描边）
        Item {
            id: gsvSteps
            visible: !wizard.toolsWorkflow && !wizard.editingTts
            Layout.fillWidth: true
            Layout.preferredHeight: visible ? wizard.gsvStepsHeight : 0
            Row {
                x: 20
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8
                Repeater {
                    model: wizard.toolsWorkflow ? [] : wizard.gsvStepLabels
                    delegate: Rectangle {
                        id: gsvCapsule
                        required property int index
                        required property string modelData
                        readonly property bool done: index < wizard.gsvStepIndex
                        readonly property bool active: index === wizard.gsvStepIndex
                        height: 28
                        width: gsvCapsuleRow.implicitWidth + 17
                        radius: Shell.theme.radiusPill
                        color: active ? Shell.theme.accent
                             : done ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.success.r,
                                                                          Shell.theme.success.g,
                                                                          Shell.theme.success.b, 0.10))
                             : Shell.theme.surface
                        border.width: 1
                        border.color: active ? Shell.theme.accent
                                    : done ? Qt.tint(Shell.theme.surface, Qt.rgba(Shell.theme.success.r,
                                                                              Shell.theme.success.g,
                                                                              Shell.theme.success.b, 0.25))
                                    : Shell.theme.borderStrong
                        Row {
                            id: gsvCapsuleRow
                            anchors.centerIn: parent
                            spacing: 6
                            Rectangle {
                                width: 19
                                height: 19
                                radius: 9.5
                                anchors.verticalCenter: parent.verticalCenter
                                color: gsvCapsule.active ? Qt.rgba(1, 1, 1, 0.28)
                                     : gsvCapsule.done ? Qt.tint(gsvCapsule.color, Qt.rgba(1, 1, 1, 0.45))
                                     : Shell.theme.surfaceAlt
                                Text {
                                    anchors.centerIn: parent
                                    text: gsvCapsule.done ? "✓" : (gsvCapsule.index + 1)
                                    textFormat: Text.PlainText
                                    color: gsvCapsule.active ? Shell.theme.onAccent
                                         : gsvCapsule.done ? Shell.theme.success
                                         : Shell.theme.textDisabled
                                    font.pixelSize: 11
                                    font.family: "Cascadia Mono, Consolas"
                                    font.weight: Font.DemiBold
                                }
                            }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                text: gsvCapsule.modelData
                                textFormat: Text.PlainText
                                color: gsvCapsule.active ? Shell.theme.onAccent
                                     : gsvCapsule.done ? Shell.theme.success
                                     : Shell.theme.textDisabled
                                font.pixelSize: 12
                                font.weight: gsvCapsule.active ? Font.Bold : Font.Normal
                            }
                        }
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
        Item { visible: wizard.toolsWorkflow; Layout.preferredHeight: 17 }
        FieldLabel {
            visible: wizard.toolsWorkflow && !wizard.editingTts
            text: Shell.projectWizard.stepTitle
            font.pixelSize: 19
            Layout.bottomMargin: 8
        }
        ScrollView {
            id: bodyScroll
            objectName: "projectWizardBody"
            visible: wizard.toolsWorkflow || wizard.editingTts
            Layout.leftMargin: wizard.editingTts ? 20 : 0
            Layout.rightMargin: wizard.editingTts ? 20 : 0
            Layout.topMargin: wizard.editingTts ? 16 : 0
            Layout.bottomMargin: wizard.editingTts ? 16 : 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            // Allocate the remaining panel height, not a size hint derived from
            // scroll content that itself depends on the available viewport.
            Layout.preferredHeight: 0
            Layout.minimumHeight: 0
            clip: true
            contentWidth: availableWidth
            contentHeight: stepExtent.height
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ScrollBar.vertical: VScrollBar { compact: true; policy: ScrollBar.AsNeeded }
            Item {
                id: stepExtent
                width: bodyScroll.availableWidth
                // 预选窗口随表单收放，不能再由视口高度反推内容高度。
                height: Math.max(wizard.editingTts ? 0 : bodyScroll.availableHeight,
                                 stepLoader.item ? stepLoader.item.implicitHeight : 0)
                Loader {
                    id: stepLoader
                    active: wizard.toolsWorkflow || wizard.editingTts
                    width: stepExtent.width
                    opacity: wizard.stepReveal
                    transform: Translate { x: (1 - wizard.stepReveal) * wizard.stepDirection * 8 }
                    enabled: !wizard.working
                    sourceComponent: wizard.editingTts ? existingTtsStep
                                   : wizard.stepId === "category" ? categoryStep
                                   : wizard.stepId === "name" ? nameStep
                                   : wizard.stepId === "language" ? languageStep
                                   : wizard.stepId === "speakers" ? speakerStep
                                   : wizard.stepId === "lyrics" ? lyricsStep : null
                    onLoaded: {
                        if (wizard.continuousMotion && wizard.visible) Qt.callLater(stepEnter.restart)
                        else wizard.stepReveal = 1
                        Qt.callLater(wizard.focusStep)
                    }
                }
            }
        }
        // 内容区：20px 内边距，说明行 + 步骤内容
        Item {
            visible: !wizard.toolsWorkflow && !wizard.editingTts
            Layout.fillWidth: true
            Layout.fillHeight: visible
            Layout.minimumHeight: 0
            Layout.preferredHeight: visible ? wizard.gsvBodyHeight : 0
            ColumnLayout {
                anchors.fill: parent
                anchors.leftMargin: 20
                anchors.rightMargin: 20
                anchors.topMargin: 20
                // 内容区与 footer 的间距固定 16
                anchors.bottomMargin: wizard.toolsWorkflow ? 8 : 16
                spacing: 14
                ScrollView {
                    id: gsvBodyScroll
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    contentWidth: availableWidth
                    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                    ScrollBar.vertical: VScrollBar { compact: true; policy: ScrollBar.AsNeeded }
                    Item {
                        id: gsvStepExtent
                        width: gsvBodyScroll.availableWidth
                        height: Math.max(gsvBodyScroll.availableHeight,
                                         gsvStepLoader.item ? gsvStepLoader.item.implicitHeight : 0)
                        Loader {
                            id: gsvStepLoader
                            active: !wizard.toolsWorkflow && !wizard.editingTts
                            width: gsvStepExtent.width
                            enabled: !wizard.working
                            sourceComponent: wizard.stepId === "category" ? categoryStep
                                           : wizard.stepId === "name" ? nameStep
                                           : wizard.stepId === "language" ? languageStep
                                           : wizard.stepId === "speakers" ? speakerStep
                                           : wizard.stepId === "lyrics" ? lyricsStep : null
                            onLoaded: Qt.callLater(wizard.focusStep)
                        }
                    }
                }
            }
        }
        Text {
            id: wizardError
            Layout.fillWidth: true
            visible: text !== ""
            Layout.minimumHeight: visible ? 20 : 0
            Layout.leftMargin: wizard.toolsWorkflow ? 0 : 20
            Layout.rightMargin: wizard.toolsWorkflow ? 0 : 20
            text: wizard.editingTts ? Shell.projectTtsError
                  : Shell.projectWizard.loading ? wizard.text("project.wizard.loading")
                  : Shell.projectWizard.validating ? wizard.text("project.wizard.validating") : Shell.projectWizard.errorText
            textFormat: Text.PlainText
            color: wizard.toolsWorkflow
                   ? Shell.projectWizard.loading || Shell.projectWizard.validating ? Shell.theme.textSecondary : Shell.theme.failure
                   : Shell.projectWizard.loading || Shell.projectWizard.validating ? Shell.theme.textSecondary : Shell.theme.danger
            font.pixelSize: 12
            wrapMode: Text.WordWrap
        }
        // 底栏：上一步（>1 步）+ 主按钮
        Item {
            visible: !wizard.toolsWorkflow
            Layout.fillWidth: true
            Layout.preferredHeight: visible ? wizard.gsvFooterHeight : 0
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                height: 1
                color: Shell.theme.border
            }
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 20
                anchors.rightMargin: 20
                spacing: 9
                FxButton {
                    Layout.preferredHeight: 32
                    visible: !wizard.editingTts && Shell.projectWizard.step > 0
                    label: wizard.text("project.wizard.back")
                    enabled: Shell.projectWizard.canGoBack && !wizard.working
                    onActivated: Shell.projectWizard.back()
                }
                Item { Layout.fillWidth: true }
                PrimaryButton {
                    objectName: "projectWizardNext"
                    Layout.preferredHeight: 32
                    readonly property var owner: wizard.editingTts && Shell.preselectionSpeaker
                          ? (Shell.projectTts.speakers || []).find(row => row.id === Shell.preselectionSpeaker) : null
                    label: wizard.editingTts ? (Shell.preselectionSpeaker ? wizard.text("flow.models.external.configure")
                                                                           : wizard.text("project.wizard.close"))
                           : Shell.projectWizard.creating ? wizard.text("project.wizard.creating")
                           : Shell.projectWizard.step === Shell.projectWizard.stepCount - 1
                             ? wizard.text("project.wizard.create") : wizard.text("project.wizard.next")
                    enabled: !wizard.working && (wizard.editingTts
                             ? !Shell.preselectionSpeaker || (!!owner && (Shell.patchDeskActive
                                ? Shell.infer.productionSpeakerId === owner.id && Shell.infer.productionModelVersion === owner.version
                                : Shell.training.currentSpeakerId === owner.id && Shell.training.versionLabel === owner.version))
                             : Shell.projectWizard.canContinue)
                    onActivated: {
                        if (!wizard.editingTts) { Shell.projectWizard.next(); return }
                        wizard.dismiss()
                        if (Shell.preselectionSpeaker) Shell.returnToExternalModel()
                    }
                }
            }
        }
        Item { visible: wizard.toolsWorkflow; Layout.preferredHeight: 8 }
        RowLayout {
            visible: wizard.toolsWorkflow
            Layout.fillWidth: true
            Item { visible: !wizard.toolsWorkflow; Layout.fillWidth: true }
            FxButton {
                objectName: "projectWizardBack"
                // 第一步只有「下一步」，不显示回退按钮
                visible: !wizard.editingTts && Shell.projectWizard.step > 0
                label: wizard.text("project.wizard.back")
                enabled: Shell.projectWizard.canGoBack && !wizard.working
                onActivated: Shell.projectWizard.back()
            }
            Item { visible: wizard.toolsWorkflow; Layout.fillWidth: true }
            PrimaryButton {
                objectName: "projectWizardNextTools"
                readonly property var owner: wizard.editingTts && Shell.preselectionSpeaker
                      ? (Shell.projectTts.speakers || []).find(row => row.id === Shell.preselectionSpeaker) : null
                label: wizard.editingTts ? (Shell.preselectionSpeaker ? wizard.text("flow.models.external.configure")
                                                                       : wizard.text("project.wizard.close"))
                       : Shell.projectWizard.creating ? wizard.text("project.wizard.creating")
                       : wizard.currentStep === Shell.projectWizard.stepCount - 1
                         ? wizard.text("project.wizard.create") : wizard.text("project.wizard.next")
                enabled: !wizard.working && (wizard.editingTts
                         ? !Shell.preselectionSpeaker || (!!owner && (Shell.workspaceTab === 1
                              ? Shell.infer.productionSpeakerId === owner.id && Shell.infer.productionModelVersion === owner.version
                              : Shell.training.currentSpeakerId === owner.id && Shell.training.versionLabel === owner.version))
                         : Shell.projectWizard.canContinue)
                onActivated: {
                    if (!wizard.editingTts) { Shell.projectWizard.next(); return }
                    wizard.dismiss()
                    if (Shell.preselectionSpeaker) Shell.returnToExternalModel()
                }
            }
        }
    }

    Component {
        id: existingTtsStep
        ProjectTtsSelection {
            engines: Shell.projectTts.engines || []
            versions: Shell.projectTts.versions || []
            engine: Shell.projectTts.engine || ""
            speakers: Shell.projectTts.speakers || []
            busy: Shell.projectTtsPending
            focusSpeakerId: Shell.preselectionSpeaker
            onVersionChosen: (speakerId, version, previousVersion) => Shell.saveProjectTts(speakerId, version, previousVersion)
            onFocusRequested: function(selector) {
                const flick = bodyScroll.contentItem
                if (!flick || !wizard.visible) return
                const y = selector.mapToItem(flick.contentItem, 0, 0).y
                if (y < flick.contentY || y + selector.height > flick.contentY + flick.height)
                    flick.contentY = Math.max(0, Math.min(flick.contentHeight - flick.height, y - 8))
            }
        }
    }
        Component {
        id: categoryStep
        ColumnLayout {
            // ：提示行 → 类别卡固定 10px；卡片占满内容区上部
            spacing: 10
            function focusDefault() {
                if (Shell.projectWizard.category === "land") landChoice.forceActiveFocus()
                else airChoice.forceActiveFocus()
            }
            // lineHeight 1.6 行盒），避免单行文本 item 高 41px 把间距撑成 ~35px
            Text {
                id: categoryHint
                Layout.fillWidth: true
                // 行盒钉到 14px：字体回退/offscreen 字体度量下 Text 固有行盒远高于字形
                Layout.preferredHeight: wizard.toolsWorkflow ? categoryHint.implicitHeight : 14
                Layout.minimumHeight: wizard.toolsWorkflow ? categoryHint.implicitHeight : 14
                Layout.maximumHeight: wizard.toolsWorkflow ? categoryHint.implicitHeight : 14
                verticalAlignment: Text.AlignVCenter
                text: wizard.text(wizard.toolsWorkflow ? "project.wizard.body.category.tools" : "project.wizard.body.category")
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: 12
                wrapMode: Text.WordWrap
            }
            RowLayout {
                Layout.fillWidth: true
                // 卡片贴提示行向下排（顶部对齐）：布局单元格高于卡片上限时，剩余白留
                Layout.alignment: Qt.AlignTop
                // 类别卡高度随内容区拉伸（1440×1000 约 170 高）；旧工具流程保持居中概览
                Layout.fillHeight: !wizard.toolsWorkflow
                Layout.minimumHeight: wizard.toolsWorkflow ? 0 : 130
                Layout.topMargin: wizard.toolsWorkflow
                                 ? 10 + Math.max(0, (bodyScroll.availableHeight - categoryHint.implicitHeight - 210) / 2)
                                 : 0
                spacing: wizard.toolsWorkflow ? 16 : 12
                WizardChoice {
                    id: airChoice
                    objectName: "projectWizardAir"
                    Layout.fillWidth: true
                    Layout.fillHeight: !wizard.toolsWorkflow
                    Layout.minimumHeight: wizard.toolsWorkflow ? 0 : 130
                    // 上限贴观感，避免大窗拉得过高
                    Layout.maximumHeight: wizard.toolsWorkflow ? Number.POSITIVE_INFINITY : 170
                    label: wizard.text(wizard.toolsWorkflow ? "project.wizard.category.air.tools" : "project.wizard.category.air")
                    selected: Shell.projectWizard.category === "air"
                    onActivated: Shell.projectWizard.setCategory("air")
                }
                WizardChoice {
                    id: landChoice
                    objectName: "projectWizardLand"
                    Layout.fillWidth: true
                    Layout.fillHeight: !wizard.toolsWorkflow
                    Layout.minimumHeight: wizard.toolsWorkflow ? 0 : 130
                    Layout.maximumHeight: wizard.toolsWorkflow ? Number.POSITIVE_INFINITY : 170
                    label: wizard.text(wizard.toolsWorkflow ? "project.wizard.category.land.tools" : "project.wizard.category.land")
                    selected: Shell.projectWizard.category === "land"
                    onActivated: Shell.projectWizard.setCategory("land")
                }
            }
        }
    }
    Component {
        id: nameStep
        ColumnLayout {
            spacing: 10
            function focusDefault() { nameField.forceActiveFocus() }
            BodyHint { text: wizard.text("project.wizard.body.name") }
            FieldLabel { text: wizard.text("project.wizard.field.name") }
            WizardField {
                id: nameField
                objectName: "projectWizardName"
                Layout.fillWidth: true
                maximumLength: 100
                placeholderText: wizard.text("project.wizard.name.placeholder")
                Accessible.name: wizard.text("project.wizard.field.name")
                Binding on text { value: Shell.projectWizard.name; when: !nameField.activeFocus; restoreMode: Binding.RestoreNone }
                onTextEdited: Shell.projectWizard.setName(text)
                onAccepted: if (Shell.projectWizard.canContinue && !wizard.working) Shell.projectWizard.next()
            }
            Item { Layout.preferredHeight: 8 }
            FieldLabel { text: wizard.text("project.wizard.field.parent") }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                WizardField {
                    objectName: "projectWizardParent"
                    Layout.fillWidth: true
                    text: Shell.projectWizard.parentPath
                    readOnly: true
                    selectByMouse: true
                    Accessible.name: wizard.text("project.wizard.parent.accessible")
                }
                FxButton {
                    objectName: "projectWizardChooseParent"
                    Layout.preferredHeight: 34
                    label: wizard.text("project.wizard.parent.choose")
                    onActivated: {
                        parentDialog.requestGeneration = wizard.draftGeneration
                        parentDialog.open()
                    }
                }
            }
            BodyHint {
                objectName: "projectWizardPathPreview"
                readonly property string parentPath: Shell.projectWizard.parentPath
                readonly property string shownName: Shell.projectWizard.name.trim() !== ""
                                                    ? Shell.projectWizard.name.trim() : wizard.text("project.wizard.step.name")
                text: parentPath === "" ? wizard.text("project.wizard.parent.required")
                      : wizard.text("project.wizard.path_preview", {value0: parentPath
                            + (/[\\/]$/.test(parentPath) ? "" : "/") + shownName})
            }
            // 稿子：封面预览 168x105 的 16:10 框 + 右侧标题/按钮/说明
            RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: 4
                spacing: 12
                Item {
                    id: coverPreview
                    Layout.preferredWidth: 168
                    Layout.preferredHeight: 105
                    clip: true
                    readonly property bool customCover: Shell.projectWizard.coverSource.toString() !== ""
                    readonly property real sourceWidth: Math.max(1, previewImage.sourceSize.width)
                    readonly property real sourceHeight: Math.max(1, previewImage.sourceSize.height)
                    readonly property real zoom: customCover ? Shell.projectWizard.coverZoom : 1
                    readonly property real imageScale: Math.max(width / sourceWidth, height / sourceHeight) * zoom
                    Rectangle {
                        anchors.fill: parent
                        radius: 8
                        color: Shell.theme.surfaceAlt
                        border.width: 1
                        border.color: Shell.theme.border
                    }
                    Image {
                        id: previewImage
                        anchors.fill: parent
                        source: coverPreview.customCover ? Shell.projectWizard.coverSource : "qrc:/assets/default-cover.png"
                        asynchronous: true
                        autoTransform: true
                        fillMode: Image.PreserveAspectCrop
                    }
                    Text {
                        anchors.centerIn: parent
                        text: "默认封面"
                        textFormat: Text.PlainText
                        color: Shell.theme.textDisabled
                        font.pixelSize: 10
                        visible: !coverPreview.customCover
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 7
                    FieldLabel { Layout.fillWidth: true; text: wizard.text("project.cover.title") + " · 16:10" }
                    Flow {
                        Layout.fillWidth: true
                        Layout.preferredHeight: implicitHeight
                        spacing: 6
                        FxButton {
                            objectName: "projectCoverChoose"
                            Layout.preferredHeight: 32
                            label: wizard.text("project.cover.choose")
                            onActivated: { projectCoverPicker.requestGeneration = wizard.draftGeneration; projectCoverPicker.open() }
                        }
                        FxButton {
                            visible: coverPreview.customCover
                            Layout.preferredHeight: 32
                            label: wizard.text("project.cover.frame")
                            onActivated: projectCoverCrop.choose(Shell.projectWizard.coverSource, true)
                        }
                        FxButton {
                            visible: !coverPreview.customCover
                            Layout.preferredHeight: 32
                            label: wizard.text("project.cover.defaults")
                            onActivated: Shell.projectWizard.clearCover()
                        }
                    }
                    BodyHint { Layout.fillWidth: true; text: wizard.text("project.cover.hint") }
                }
            }
        }
    }
    Component {
        id: languageStep
        ColumnLayout {
            spacing: 10
            function focusDefault() {
                if (wizard.toolsWorkflow) toolsLanguage.forceActiveFocus()
                else languageField.forceActiveFocus()
            }
            BodyHint { text: wizard.text(wizard.toolsWorkflow ? "project.wizard.body.language.tools" : "project.wizard.body.language") }
            FieldLabel { text: wizard.text("project.wizard.field.language") }
            RowLayout {
                visible: !wizard.toolsWorkflow
                Layout.fillWidth: true
                spacing: 8
                WizardField {
                    id: languageField
                    objectName: "projectWizardLanguage"
                    Layout.fillWidth: true
                    placeholderText: wizard.text("project.wizard.language.placeholder")
                    Accessible.name: wizard.text("project.wizard.field.language")
                    Binding on text { value: Shell.projectWizard.language; when: !languageField.activeFocus; restoreMode: Binding.RestoreNone }
                    onTextEdited: Shell.projectWizard.setLanguage(text)
                    onAccepted: if (Shell.projectWizard.canContinue && !wizard.working) Shell.projectWizard.next()
                    Keys.onEscapePressed: Shell.projectWizard.requestClose()
                }
                FxButton {
                    id: languageChoose
                    objectName: "projectWizardLanguageChoose"
                    Layout.preferredHeight: 34
                    label: wizard.text("project.wizard.language.choose")
                    onActivated: languagePopup.open()
                }
                Popup {
                    id: languagePopup
                    parent: languageChoose
                    y: languageChoose.height + 4
                    width: Math.max(languageChoose.width, 150)
                    padding: 6
                    closePolicy: Popup.CloseOnPressOutside | Popup.CloseOnEscape
                    background: Rectangle {
                        radius: 8
                        color: Shell.theme.surface
                        border.width: 1
                        border.color: Shell.theme.border
                    }
                    contentItem: ColumnLayout {
                        spacing: 2
                        FxButton {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 30
                            label: wizard.text("project.wizard.language.zh")
                            onActivated: { Shell.projectWizard.setLanguage("zh"); languagePopup.close() }
                        }
                        FxButton {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 30
                            label: wizard.text("project.wizard.language.en")
                            onActivated: { Shell.projectWizard.setLanguage("en"); languagePopup.close() }
                        }
                        FxButton {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 30
                            label: wizard.text("project.wizard.language.jp")
                            onActivated: { Shell.projectWizard.setLanguage("jp"); languagePopup.close() }
                        }
                        FxButton {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 30
                            visible: Shell.projectWizard.category === "air"
                            label: wizard.text("project.wizard.language.ru")
                            onActivated: { Shell.projectWizard.setLanguage("ru"); languagePopup.close() }
                        }
                    }
                }
            }
            FxComboBox {
                id: toolsLanguage
                objectName: "projectWizardToolsLanguage"
                visible: wizard.toolsWorkflow
                Layout.fillWidth: true
                readonly property var codes: Shell.projectWizard.category === "air"
                    ? ["zh", "en", "jp", "ru"] : ["zh", "en", "jp"]
                readonly property var labels: codes.map(code => wizard.text("project.wizard.language." + code))
                model: labels
                currentIndex: codes.indexOf(Shell.projectWizard.language)
                label: currentIndex >= 0 ? labels[currentIndex] : wizard.text("project.wizard.language.choose")
                accessibleName: wizard.text("project.wizard.field.language")
                onActivated: function(index) { if (index >= 0 && index < codes.length) Shell.projectWizard.setLanguage(codes[index]) }
            }
            BodyHint { text: wizard.text(Shell.projectWizard.category === "air"
                ? "project.wizard.language.air_codes_hint" : "project.wizard.language.codes_hint") }
        }
    }
    Component {
        id: wizardTtsSelection
        ColumnLayout {
            spacing: 6
            ProjectTtsSelection {
                objectName: "projectWizardTtsSelection"
                Layout.fillWidth: true
                versionHint: wizard.text("project.tts.version_hint")
                engines: Shell.projectWizard.ttsEngines
                engine: engines.length ? engines[0].id : ""
                versions: Shell.projectWizard.ttsVersions
                speakers: Shell.projectWizard.category === "land" ? [] : Shell.projectWizard.speakers.options
                busy: wizard.working || Shell.projectWizard.ttsLoading
                onVersionChosen: function(speakerId, version, previousVersion) {
                    Shell.projectWizard.setSpeakerVersion(speakerId, version)
                }
            }
            Text {
                Layout.fillWidth: true
                text: Shell.projectWizard.ttsError
                visible: !!text
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                color: Shell.theme.failure
            }
        }
    }
    Component {
        id: speakerStep
        ColumnLayout {
            id: speakersBody
            readonly property bool land: Shell.projectWizard.category === "land"
            spacing: 10
            function focusDefault() {
                if (speakerRepeater.count > 0) speakerRepeater.itemAt(0).focusDefault()
                else addSpeaker.forceActiveFocus()
            }
            function focusLastSpeaker() {
                if (wizard.visible && wizard.stepId === "speakers" && speakerRepeater.count > 0)
                    speakerRepeater.itemAt(speakerRepeater.count - 1).focusDefault()
            }
            BodyHint { text: wizard.text("project.wizard.body.speakers") }
            Loader {
                Layout.fillWidth: true
                active: speakersBody.land
                visible: active
                sourceComponent: wizardTtsSelection
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 8
              Repeater {
                id: speakerRepeater
                model: Shell.projectWizard.speakers
                delegate: ColumnLayout {
                    id: speakerRow
                    required property int index
                    required property string speakerText
                    required property string speakerId
                    required property string speakerVersion
                    required property string reuseName
                    required property var reuseBinding
                    Layout.fillWidth: true
                    spacing: 4
                    function focusDefault() { speakerField.forceActiveFocus() }
                  RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        Layout.preferredWidth: 20
                        text: (speakerRow.index + 1).toString().padStart(2, "0")
                        textFormat: Text.PlainText
                        color: Shell.theme.textDisabled
                        font.pixelSize: 11
                        font.family: "Cascadia Mono, Consolas"
                    }
                    WizardField {
                        id: speakerField
                        objectName: "projectWizardSpeaker" + speakerRow.index
                        Layout.fillWidth: true
                        implicitHeight: 32
                        placeholderText: wizard.text("project.wizard.speaker.placeholder", {value0: speakerRow.index + 1})
                        Accessible.name: wizard.text("project.wizard.speaker.accessible")
                        Binding on text { value: speakerRow.speakerText; when: !speakerField.activeFocus; restoreMode: Binding.RestoreNone }
                        onTextEdited: Shell.projectWizard.setSpeaker(speakerRow.index, text)
                        onAccepted: if (Shell.projectWizard.canContinue && !wizard.working) Shell.projectWizard.next()
                    }
                    Loader {
                        active: speakersBody.land && Shell.projectWizard.ttsEngines.length > 0
                        visible: active
                        Layout.preferredWidth: Math.min(214, speakersBody.width * 0.28)
                        sourceComponent: ProjectTtsSelection.VersionPicker {
                            speakerId: speakerRow.speakerId
                            speakerName: speakerRow.speakerText || speakerField.placeholderText
                            selectedVersion: speakerRow.speakerVersion
                            versions: Shell.projectWizard.ttsVersions
                            enabled: !wizard.working && !Shell.projectWizard.ttsLoading
                            onActivated: index => Shell.projectWizard.setSpeakerVersion(speakerId, versions[index])
                        }
                    }
                    // PR9 能力：复用已有说话人的模型/参考卡入口（保留 WizardSpeakerImport 调用）
                    FxButton {
                        objectName: "wizardSpeakerImport_" + speakerRow.index
                        label: wizard.text("project.wizard.reuse.open")
                        compact: true
                        onActivated: speakerPicker.openFor(speakerRow.speakerId, speakerRow.reuseBinding)
                    }
                    Text {
                        text: wizard.text("project.wizard.speaker.remove")
                        textFormat: Text.PlainText
                        color: Shell.theme.textDisabled
                        font.pixelSize: 11
                        TapHandler { onTapped: Shell.projectWizard.removeSpeaker(speakerRow.index) }
                    }
                  }
                  BodyHint {
                      visible: !!speakerRow.reuseName
                      Layout.fillWidth: true
                      textFormat: Text.PlainText
                      text: wizard.text("project.wizard.reuse.bound", {value0: speakerRow.reuseName})
                            + " · " + wizard.text(speakerRow.reuseBinding.follow_model ? "project.wizard.reuse.follow"
                                                  : speakerRow.reuseBinding.include_model ? "project.wizard.reuse.fixed"
                                                  : "project.wizard.reuse.no_model")
                            + " · " + wizard.text(speakerRow.reuseBinding.card_id ? "project.wizard.reuse.card_included" : "project.wizard.reuse.no_card")
                  }
                }
              }
            }
            FxButton {
                id: addSpeaker
                objectName: "projectWizardAddSpeaker"
                label: wizard.text("project.wizard.speaker.add")
                Layout.alignment: Qt.AlignLeft
                onActivated: {
                    Shell.projectWizard.appendSpeaker()
                    Qt.callLater(speakersBody.focusLastSpeaker)
                }
            }
            RowLayout {
                visible: Shell.projectWizard.category === "land" && speakerRepeater.count > 1
                Layout.fillWidth: true
                FieldLabel { text: qsTr("默认说话人") }
                FxComboBox {
                    id: defaultSpeaker
                    objectName: "projectWizardDefaultSpeaker"
                    Layout.fillWidth: true
                    readonly property var choices: Shell.projectWizard.speakers.options
                    model: choices.map((row, index) => row.name || wizard.text("project.wizard.speaker.placeholder", {value0: index + 1}))
                    currentIndex: choices.findIndex(row => row.id === Shell.projectWizard.defaultSpeakerId)
                    label: currentIndex >= 0 ? model[currentIndex] : qsTr("请选择默认说话人")
                    accessibleName: qsTr("默认说话人")
                    onActivated: index => Shell.projectWizard.setDefaultSpeaker(choices[index].id)
                }
            }
            Loader {
                Layout.fillWidth: true
                active: !speakersBody.land
                visible: active
                sourceComponent: wizardTtsSelection
            }
        }
    }
    Component {
        id: lyricsStep
        ColumnLayout {
            spacing: 14
            function focusDefault() { fileChoiceCard.forceActiveFocus() }
            BodyHint { text: wizard.text("project.wizard.body.lyrics") }
            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 12
                Rectangle {
                    id: fileChoiceCard
                    objectName: "projectWizardLyricsFile"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 150
                    radius: 10
                    activeFocusOnTab: true
                    readonly property bool selected: Shell.projectWizard.lyricsMode === "file"
                    color: selected ? Shell.theme.tint : Shell.theme.surface
                    border.width: 1
                    border.color: selected || activeFocus ? Shell.theme.accent : Shell.theme.border
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 14
                        spacing: 7
                        Text {
                            Layout.fillWidth: true
                            text: wizard.text("project.wizard.lyrics.file").split(String.fromCharCode(10))[0]
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                        }
                        Text {
                            Layout.fillWidth: true
                            text: wizard.text("project.wizard.lyrics.file").split(String.fromCharCode(10)).slice(1).join(" ")
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: 12
                            lineHeight: 1.6
                            wrapMode: Text.WordWrap
                        }
                        Text {
                            Layout.fillWidth: true
                            text: Shell.projectWizard.lyricsPath !== ""
                                  ? Shell.projectWizard.lyricsPath.split(/[\\/]/).pop()
                                  : wizard.text("project.wizard.lyrics.none")
                            textFormat: Text.PlainText
                            color: Shell.theme.textDisabled
                            font.pixelSize: 11
                            font.family: "Cascadia Mono, Consolas"
                            elide: Text.ElideMiddle
                            ToolTip.text: Shell.projectWizard.lyricsPath
                            ToolTip.visible: lyricsPathHover.hovered && Shell.projectWizard.lyricsPath !== ""
                            HoverHandler { id: lyricsPathHover }
                        }
                        Item { Layout.fillHeight: true }
                        FxButton {
                            objectName: "projectWizardChooseLyrics"
                            Layout.preferredHeight: 30
                            Layout.alignment: Qt.AlignLeft
                            label: wizard.text("project.wizard.lyrics.browse")
                            onActivated: {
                                Shell.projectWizard.setLyricsMode("file")
                                lyricsDialog.requestGeneration = wizard.draftGeneration
                                lyricsDialog.open()
                            }
                        }
                    }
                    TapHandler { onTapped: { fileChoiceCard.forceActiveFocus(); Shell.projectWizard.setLyricsMode("file") } }
                }
                Rectangle {
                    id: laterChoiceCard
                    objectName: "projectWizardLyricsLater"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 150
                    radius: 10
                    activeFocusOnTab: true
                    readonly property bool selected: Shell.projectWizard.lyricsMode === "later"
                    color: selected ? Shell.theme.tint : Shell.theme.surface
                    border.width: 1
                    border.color: selected || activeFocus ? Shell.theme.accent : Shell.theme.border
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 14
                        spacing: 7
                        Text {
                            Layout.fillWidth: true
                            text: wizard.text("project.wizard.lyrics.later").split(String.fromCharCode(10))[0]
                            textFormat: Text.PlainText
                            color: Shell.theme.text
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                        }
                        Text {
                            Layout.fillWidth: true
                            text: wizard.text("project.wizard.lyrics.later").split(String.fromCharCode(10)).slice(1).join(" ")
                            textFormat: Text.PlainText
                            color: Shell.theme.textSecondary
                            font.pixelSize: 12
                            lineHeight: 1.6
                            wrapMode: Text.WordWrap
                        }
                        Text {
                            Layout.fillWidth: true
                            text: wizard.text("project.wizard.lyrics.slots")
                            textFormat: Text.PlainText
                            color: Shell.theme.textDisabled
                            font.pixelSize: 11
                            font.family: "Cascadia Mono, Consolas"
                        }
                    }
                    TapHandler { onTapped: { laterChoiceCard.forceActiveFocus(); Shell.projectWizard.setLyricsMode("later") } }
                }
            }
        }
    }

    Popup {
        id: closeConfirm
        objectName: "projectWizardCloseConfirm"
        visible: wizard.visible && Shell.projectWizard.showCloseConfirm
        modal: true
        dim: true
        focus: true
        // The nested popup has no Overlay while its parent is still hidden.
        // Use the owning wizard's stable content and dimensions instead.
        parent: wizard.contentItem
        anchors.centerIn: parent
        width: Math.min(wizard.toolsWorkflow ? 430 : 352, Math.max(1, wizard.width - 40))
        padding: wizard.toolsWorkflow ? 22 : 17
        closePolicy: Popup.NoAutoClose
        Overlay.modal: Rectangle { color: Qt.rgba(48 / 255, 44 / 255, 40 / 255, 0.28) }
        onOpened: keepEditing.forceActiveFocus()
        background: Rectangle {
            color: wizard.toolsWorkflow ? "#FFFFFF" : Shell.theme.surface
            radius: 12
            border.width: 1
            border.color: wizard.toolsWorkflow ? Shell.theme.border : Shell.theme.border
        }
        contentItem: ColumnLayout {
            spacing: 12
            Keys.onEscapePressed: function(event) { Shell.projectWizard.continueEditing(); event.accepted = true }
            Text {
                Layout.fillWidth: true
                text: wizard.text("project.wizard.discard.title")
                textFormat: Text.PlainText
                color: Shell.theme.text
                font.pixelSize: 13
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
            }
            Text {
                Layout.fillWidth: true
                text: wizard.text("project.wizard.discard.message")
                textFormat: Text.PlainText
                color: Shell.theme.textSecondary
                font.pixelSize: 11
                lineHeight: 1.65
                wrapMode: Text.Wrap
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 7
                Item { Layout.fillWidth: true }
                FxButton {
                    objectName: "projectWizardDiscard"
                    Layout.preferredHeight: 29
                    label: wizard.text("project.wizard.discard")
                    enabled: !Shell.projectWizard.creating
                    onActivated: Shell.projectWizard.discardClose()
                }
                PrimaryButton {
                    id: keepEditing
                    objectName: "projectWizardContinueEditing"
                    Layout.preferredHeight: 29
                    label: wizard.text("project.wizard.continue")
                    enabled: !Shell.projectWizard.creating
                    onActivated: Shell.projectWizard.continueEditing()
                }
            }
        }
    }
}
