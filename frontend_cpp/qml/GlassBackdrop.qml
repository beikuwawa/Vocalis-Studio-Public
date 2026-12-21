// 玻璃背景层引用（QML 单例）。
// Root 把装饰背景 Item 挂进来；卡片用 LiquidGlass.sourceItem 采样它。
// 为空时（独立页/测试）卡片自行回退成不透明底色。
pragma Singleton
import QtQuick

QtObject {
    property Item layer: null
}
