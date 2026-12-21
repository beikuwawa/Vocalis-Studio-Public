// 径向光晕（移植自 reference_glass/qml/Glow.qml，着色器 glow.frag）。
import QtQuick

ShaderEffect {
    id: root
    property vector2d resolution: Qt.vector2d(width, height)
    property color innerColor: "#66FFFFFF"
    property color outerColor: "#00FFFFFF"
    property vector2d center: Qt.vector2d(0.5, 0.5)
    property real radius: 200
    property real power: 1.8

    fragmentShader: Qt.resolvedUrl("shaders/glow.frag.qsb")
    onStatusChanged: if (status === ShaderEffect.Error) console.error("Glow shader:", log)
}
