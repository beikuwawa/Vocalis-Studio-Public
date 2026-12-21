// 音频页控制器（M3）：把 audio.* op、播放器与波形数据编到一处，QML 只做绑定。
//
// 惰性接管（对齐 Widgets 侧 ui_navigation.md 第二批语义）：
// - Shell 只在页面**首次可见**时把 active 置真；切走不销毁（保留滚动/选中）；
// - 上下文用「打开项目路径」做已应用键：同一项目再次可见不再发请求（省预算），
//   换项目/重新打开则键失配 → 重新拉会话（stale 防护靠键，不靠时间）；
// - 页面不可见时收到 projectOpened 只登记失效，不发请求。
#pragma once

#include <QObject>
#include <QString>
#include <QVariantMap>

#include <memory>

#include "app/audio_model.h"

namespace vocalis::app {

class I18nCatalog;
class PlaybackController;
class ServiceClient;

class AudioPageController : public QObject {
  Q_OBJECT
  Q_PROPERTY(AudioItemModel* model READ model CONSTANT)
  Q_PROPERTY(QString title READ title NOTIFY contextChanged)
  Q_PROPERTY(bool empty READ empty NOTIFY stateChanged)
  Q_PROPERTY(bool truncated READ truncated NOTIFY stateChanged)
  // 截断提示（含真实总数）：列表只回前 120 条，不写总数用户会把 120 当成项目全量。
  Q_PROPERTY(QString truncatedText READ truncatedText NOTIFY stateChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(int selectedRow READ selectedRow NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedLabel READ selectedLabel NOTIFY selectionChanged)
  Q_PROPERTY(bool hasWaveform READ hasWaveform NOTIFY waveformChanged)
  Q_PROPERTY(QString peaksPath READ peaksPath NOTIFY waveformChanged)
  Q_PROPERTY(QString peaksSha256 READ peaksSha256 NOTIFY waveformChanged)
  Q_PROPERTY(int durationMs READ durationMs NOTIFY waveformChanged)
  Q_PROPERTY(qreal positionRatio READ positionRatio NOTIFY positionChanged)
  Q_PROPERTY(int positionMs READ positionMs NOTIFY positionChanged)
  Q_PROPERTY(QString positionLabel READ positionLabel NOTIFY positionChanged)
  Q_PROPERTY(QString durationLabel READ durationLabel NOTIFY waveformChanged)
  Q_PROPERTY(bool playing READ playing NOTIFY playingChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)
  Q_PROPERTY(QString errorText READ errorText NOTIFY stateChanged)

 public:
  AudioPageController(ServiceClient* client, I18nCatalog* i18n,
                      QObject* parent = nullptr);
  ~AudioPageController() override;

  AudioItemModel* model() const;
  QString title() const { return title_; }
  bool empty() const { return model()->empty(); }
  bool truncated() const { return truncated_; }
  QString truncatedText() const;
  bool busy() const { return busy_; }
  int selectedRow() const { return selected_row_; }
  QString selectedLabel() const;
  bool hasWaveform() const { return !peaks_path_.isEmpty(); }
  QString peaksPath() const { return peaks_path_; }
  QString peaksSha256() const { return peaks_sha_; }
  int durationMs() const { return duration_ms_; }
  qreal positionRatio() const;
  int positionMs() const;
  QString positionLabel() const;
  QString durationLabel() const;
  bool playing() const;
  // 错误面：errorLabel = 目录渲染文案；errorText = 后端诊断原文（detail）。
  QString errorLabel() const;
  QString errorText() const { return error_text_; }

  // Shell 调用（纯 C++，不经 QML 处理器）：页面可见性驱动的惰性接管。
  void setActive(bool active);
  bool active() const { return active_; }

  Q_INVOKABLE void selectRow(int row);
  Q_INVOKABLE void togglePlay();
  Q_INVOKABLE void seekRatio(qreal ratio);
  // 波形点击定位：QML 只报像素与轨道宽度，比例换算留在 C++（零 JS 算术）。
  Q_INVOKABLE void seekPixel(qreal x, qreal width);
  Q_INVOKABLE void reload();

  // 自检（钉用）
  int appliedGeneration() const { return applied_generation_; }
  PlaybackController* player() { return player_.get(); }

 signals:
  void contextChanged();
  void stateChanged();
  void selectionChanged();
  void waveformChanged();
  void positionChanged();
  void playingChanged();

 private:
  void applyContext();          // 真正发请求（只在可见时）
  void invalidate();            // 上下文变了：作废已应用键
  void onSessionOpened();
  void onSessionFailed();
  void onWaveformChanged();
  void onWaveformFailed();
  void syncPosition();

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;  // 目录渲染 title / errorLabel；切语言重发通知
  //: 无客户端时的空替身（QML 绑定要一个稳定对象，不能返回 nullptr）。
  AudioItemModel fallback_model_;
  std::unique_ptr<PlaybackController> player_;
  QString title_;
  QString applied_path_;        // 已应用键 = 打开项目路径
  int applied_generation_ = 0;
  int project_generation_ = 0;  // 每次 projectOpened 自增（stale 判据）
  bool truncated_ = false;
  bool busy_ = false;
  bool active_ = false;
  int selected_row_ = -1;
  QString selected_id_;
  QString peaks_path_;
  QString peaks_sha_;
  int duration_ms_ = 0;
  int position_ms_ = 0;
  QString error_code_;          // 稳定错误码（渲染在 errorLabel() 现做）
  QVariantMap error_params_;
  QString error_text_;
};

}  // namespace vocalis::app
