// 波形 + 时间轴自绘项（M3）：QQuickItem + updatePaintNode + QQmlParserStatus。
//
// 设计依据（docs/gui_optimization_research_20261027.md）：
// - §2.7：自绘用 `QQuickItem::updatePaintNode`，不用 `QQuickRhiItem`（6.7 技术预览，
//   API/二进制兼容无保证）；
// - §10.11-3（源码核查）：独立 uniform 无 UBO 通路，80 字节不是天花板；大块采样走
//   **数据纹理或顶点属性**。本项走顶点属性：每列两个三角（min/max 包络），
//   1024 列 ≈ 4k 顶点，与文本量级同阶，且能参与场景图批处理；
// - §3 rule 8 / frontend_qml.md §3.8：`componentComplete()` 里才做昂贵初始化
//   （读 peaks 文件、建几何），属性逐个赋值期间不计算；
// - §P0-4：delegate 内禁 clip、禁 layer、禁阴影 —— 本项自身不设任何离屏层。
//
// 数据来源：服务把峰值写入文件并在信封里只带「路径 + SHA256 + 列数」（协议 §2
// 大块数据不过 IPC）。文件格式见 peaksheader 注释；损坏/缺失一律降级为空波形，
// 不抛异常、不阻塞 GUI（读失败只 `dataError` 通知，界面画空态）。
#pragma once

#include <QColor>
#include <QQuickItem>
#include <QString>
#include <QtQml/qqml.h>

class QSGGeometryNode;

namespace vocalis::app {

// peaks 文件（小端）：
//   offset 0  : char[4] magic = "VOCP"
//   offset 4  : quint16 version = 1
//   offset 6  : quint16 reserved = 0
//   offset 8  : quint32 columns
//   offset 12 : float32[columns * 2]  —— 每列 (min, max)，范围 -1..1
// 文件总长必须恰为 12 + columns * 8，否则视为损坏。
struct PeaksHeader {
  char magic[4];
  quint16 version;
  quint16 reserved;
  quint32 columns;
};
static_assert(sizeof(PeaksHeader) == 12, "peaks header must be 12 bytes (cross-language contract with the service writer)");

//: 解析结果（纯函数，可离线单测——不需要场景图就能钉住跨语言契约）。
struct PeaksData {
  QVector<float> samples;  // 交错：samples[2i]=min, samples[2i+1]=max
  int columns = 0;
  QString error;           // 空 = 成功；否则是稳定的降级码
};

PeaksData parse_peaks_blob(const QByteArray& blob);

class WaveformItem : public QQuickItem {
  Q_OBJECT
  // 进 Vocalis 模块的 qmldir（qt_add_qml_module 在 vocalis_frontend_core 上），
  // qmllint 因此能静态解析本类型——运行期 qmlRegisterType 看不见，已弃用。
  // QML_ADDED_IN_VERSION 必须与模块版本一致，否则 qmltyperegistrar 给出
  // exportMetaObjectRevisions=256，qmllint 无法把它匹配到 1.0（实测会静默跳过）。
  QML_NAMED_ELEMENT(WaveformItem)
  QML_ADDED_IN_VERSION(1, 0)

  Q_PROPERTY(QString peaksPath READ peaksPath WRITE setPeaksPath NOTIFY dataChanged)
  Q_PROPERTY(QString peaksSha256 READ peaksSha256 WRITE setPeaksSha256 NOTIFY dataChanged)
  Q_PROPERTY(bool hasData READ hasData NOTIFY dataChanged)
  Q_PROPERTY(QString dataError READ dataError NOTIFY dataChanged)
  Q_PROPERTY(qint64 durationMs READ durationMs WRITE setDurationMs NOTIFY dataChanged)
  Q_PROPERTY(QColor waveColor READ waveColor WRITE setWaveColor NOTIFY styleChanged)
  Q_PROPERTY(QColor tickColor READ tickColor WRITE setTickColor NOTIFY styleChanged)
  Q_PROPERTY(QColor baselineColor READ baselineColor WRITE setBaselineColor NOTIFY styleChanged)
  // 自检读数（门/钉用，C++ 侧采样）：几何里实际写进去的列数与顶点数。
  // 刻意不带 NOTIFY —— 值在 updatePaintNode 里定型，渲染线程上不得发信号；
  // QML 不应绑定这两个读数。
  Q_PROPERTY(int renderedColumns READ renderedColumns)
  Q_PROPERTY(int renderedVertices READ renderedVertices)

 public:
  explicit WaveformItem(QQuickItem* parent = nullptr);
  static void prefetch(const QString& path, const QString& sha);

  QString peaksPath() const { return peaks_path_; }
  QString peaksSha256() const { return peaks_sha_; }
  bool hasData() const { return columns_ > 0; }
  QString dataError() const { return data_error_; }
  qint64 durationMs() const { return duration_ms_; }
  QColor waveColor() const { return wave_color_; }
  QColor tickColor() const { return tick_color_; }
  QColor baselineColor() const { return baseline_color_; }
  int renderedColumns() const { return rendered_columns_; }
  int renderedVertices() const { return rendered_vertices_; }

  void setPeaksPath(const QString& path);
  void setPeaksSha256(const QString& sha);
  void setDurationMs(qint64 ms);
  void setWaveColor(const QColor& color);
  void setTickColor(const QColor& color);
  void setBaselineColor(const QColor& color);

  // QQuickItem 自身已经实现 QQmlParserStatus（再多继承一层会 C4584 且
  // static_cast 到 QQmlParserStatus 有歧义）——直接覆盖 componentComplete()
  // 即等价于「属性全部赋值完成后才做昂贵初始化」。
  void componentComplete() override;

  QSGNode* updatePaintNode(QSGNode* node, UpdatePaintNodeData* data) override;

 signals:
  void dataChanged();
  void styleChanged();

 protected:
  void geometryChange(const QRectF& newGeometry, const QRectF& oldGeometry) override;
  void displayPeakEnvelope(const PeaksData& peaks);

 private:
  void applyPeaks(const PeaksData& peaks);
  void reload();
  static void requestPeaks(const QString& path, const QString& sha, WaveformItem* item);
  void scheduleReload();
  void markGeometryDirty();

  QString peaks_path_;
  QString peaks_sha_;
  QString data_error_;
  qint64 duration_ms_ = 0;
  QColor wave_color_ = QColor("#ff7a1a");
  QColor tick_color_ = QColor("#c9ced6");
  QColor baseline_color_ = QColor("#e6e8ec");

  QVector<float> peaks_;  // 交错存放：peaks_[2i] = min, peaks_[2i+1] = max
  int columns_ = 0;
  int rendered_columns_ = 0;
  int rendered_vertices_ = 0;
  bool complete_ = false;
  bool reload_pending_ = false;
};

}  // namespace vocalis::app
