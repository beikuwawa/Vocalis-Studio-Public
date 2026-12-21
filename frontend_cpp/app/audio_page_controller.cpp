#include "app/audio_page_controller.h"

#include <algorithm>

#include "app/i18n_catalog.h"
#include "app/playback_controller.h"
#include "app/service_client.h"

namespace vocalis::app {
namespace {

QString mmss(int ms) {
  if (ms <= 0) return QStringLiteral("0:00");
  const int total = ms / 1000;
  return QStringLiteral("%1:%2")
      .arg(total / 60)
      .arg(total % 60, 2, 10, QLatin1Char('0'));
}

}  // namespace

AudioPageController::AudioPageController(ServiceClient* client, I18nCatalog* i18n,
                                         QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n),
      fallback_model_(i18n), player_(std::make_unique<PlaybackController>()) {
  if (i18n_) {
    // 切语言：标题（audio.tools_title）与错误文案按目录现算，合并一轮重发。
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      emit contextChanged();
      emit stateChanged();
    });
  }
  if (client_) {
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      ++project_generation_;
      invalidate();
      if (active_) applyContext();
    });
    connect(client_, &ServiceClient::audioSessionChanged, this,
            &AudioPageController::onSessionOpened);
    connect(client_, &ServiceClient::audioSessionFailed, this,
            &AudioPageController::onSessionFailed);
    connect(client_, &ServiceClient::waveformChanged, this,
            &AudioPageController::onWaveformChanged);
    connect(client_, &ServiceClient::waveformFailed, this,
            &AudioPageController::onWaveformFailed);
    connect(client_, &ServiceClient::busyChanged, this, [this] {
      const bool busy = client_->busy();
      if (busy == busy_) return;
      busy_ = busy;
      emit stateChanged();
    });
  }
  connect(player_.get(), &PlaybackController::positionChanged, this,
          &AudioPageController::syncPosition);
  connect(player_.get(), &PlaybackController::playingChanged, this,
          [this] { emit playingChanged(); });
  connect(player_.get(), &PlaybackController::readyChanged, this,
          [this] { emit waveformChanged(); });
}

AudioPageController::~AudioPageController() = default;

AudioItemModel* AudioPageController::model() const {
  // 单一真值来源：条目由 ServiceClient::audio_model_ 持有（会话应答直接落那里）。
  // 页面只做投影与选中，不复制一份列表——复制会立刻分叉。
  return client_ ? client_->audioModel() : const_cast<AudioItemModel*>(&fallback_model_);
}

QString AudioPageController::truncatedText() const {
  if (!truncated_ || !i18n_ || !client_) return QString();
  return i18n_->text(QStringLiteral("audio.truncated"))
         + QStringLiteral(" · ")
         + i18n_->text(QStringLiteral("flow.ratio"),
                       {{QStringLiteral("done"), client_->audioCount()},
                        {QStringLiteral("total"), client_->audioTotal()}});
}

QString AudioPageController::selectedLabel() const {
  return selected_row_ >= 0 ? model()->labelAt(selected_row_) : QString();
}

QString AudioPageController::errorLabel() const {
  if (!i18n_ || error_code_.isEmpty()) return error_code_;
  return i18n_->message(error_code_, error_params_);
}

qreal AudioPageController::positionRatio() const {
  if (duration_ms_ <= 0) return 0.0;
  return std::clamp(static_cast<double>(position_ms_) / duration_ms_, 0.0, 1.0);
}

int AudioPageController::positionMs() const { return position_ms_; }

QString AudioPageController::positionLabel() const { return mmss(position_ms_); }

QString AudioPageController::durationLabel() const { return mmss(duration_ms_); }

bool AudioPageController::playing() const { return player_ && player_->playing(); }

void AudioPageController::setActive(bool active) {
  if (active_ == active) return;
  active_ = active;
  if (active_) {
    // 首次可见才接管；已应用过同一项目则只做一次廉价的空转（不花消息预算）。
    applyContext();
  } else {
    player_->pause();  // 页不可见不继续出声；位置保留，回来接着放
  }
}

void AudioPageController::invalidate() {
  applied_path_.clear();
  applied_generation_ = -1;
}

void AudioPageController::applyContext() {
  if (!client_) return;
  const QString path = client_->openedPath();
  if (path.isEmpty()) {
    error_code_ = QStringLiteral("no_project");
    error_text_.clear();
    title_.clear();
    model()->clear();
    truncated_ = false;
    emit contextChanged();
    emit stateChanged();
    return;
  }
  if (!applied_path_.isEmpty() && applied_path_ == path
      && applied_generation_ == project_generation_) {
    return;  // 已应用：切回页面不再发请求
  }
  applied_path_ = path;
  applied_generation_ = project_generation_;
  error_code_.clear();
  error_text_.clear();
  client_->openAudioSession(path);
}

void AudioPageController::reload() {
  invalidate();
  if (active_) applyContext();
}

void AudioPageController::onSessionOpened() {
  title_ = client_->audioWorkflow() != QLatin1String("tools")
               ? client_->audioName()
               : (i18n_ ? i18n_->text(QStringLiteral("audio.tools_title"),
                                      {{QStringLiteral("name"), client_->audioName()}})
                        : client_->audioName());
  truncated_ = client_->audioTruncated();
  busy_ = client_->busy();
  error_code_.clear();
  error_text_.clear();
  // 选中项不跨会话保留：换项目后行号无意义。
  if (selected_row_ >= 0) {
    selected_row_ = -1;
    selected_id_.clear();
    emit selectionChanged();
  }
  peaks_path_.clear();
  peaks_sha_.clear();
  duration_ms_ = 0;
  position_ms_ = 0;
  player_->clear();
  emit contextChanged();
  emit stateChanged();
  emit waveformChanged();
  emit positionChanged();
}

void AudioPageController::onSessionFailed() {
  busy_ = client_->busy();
  error_code_ = client_->lastErrorCode();
  error_params_ = client_->lastErrorParams();
  error_text_ = client_->lastErrorDetail();
  model()->clear();
  // 问题6：applyContext 在发请求之前就记下「已应用」，失败后不清这条记录的话，
  // 之后每次 setActive(true) 都会早退，永远不再重试 —— 列表就此空成「没有槽位」。
  // 清掉它：下一次「页面/项目状态变化」会重新拉一次。不装定时器，天然有界。
  invalidate();
  emit stateChanged();
}

void AudioPageController::selectRow(int row) {
  if (row < 0 || row >= model()->count()) return;
  // 空槽位不可选：走过去只会得到「槽位音频不存在」错误（真窗 --select 空项目实证）。
  if (!model()->hasAudioAt(row)) return;
  if (row == selected_row_) return;
  selected_row_ = row;
  selected_id_ = model()->idAt(row);
  peaks_path_.clear();
  peaks_sha_.clear();
  duration_ms_ = 0;
  position_ms_ = 0;
  player_->clear();
  emit selectionChanged();
  emit waveformChanged();
  emit positionChanged();
  client_->requestWaveform(selected_id_);
}

void AudioPageController::onWaveformChanged() {
  peaks_path_ = client_->waveformPath();
  peaks_sha_ = client_->waveformSha256();
  duration_ms_ = client_->waveformDurationMs();
  position_ms_ = 0;
  player_->load(client_->waveformItemId(), client_->waveformAudioPath(), duration_ms_);
  error_code_.clear();
  error_params_.clear();
  error_text_.clear();
  emit waveformChanged();
  emit positionChanged();
  emit stateChanged();
}

void AudioPageController::onWaveformFailed() {
  error_code_ = client_->lastErrorCode();
  error_params_ = client_->lastErrorParams();
  error_text_ = client_->lastErrorDetail();
  emit stateChanged();
}

void AudioPageController::syncPosition() {
  position_ms_ = player_ ? player_->positionMs() : 0;
  emit positionChanged();
}

void AudioPageController::togglePlay() {
  if (!player_ || !hasWaveform()) return;
  player_->toggle();
}

void AudioPageController::seekRatio(qreal ratio) {
  if (!player_ || !hasWaveform()) return;
  player_->seekRatio(ratio);
}

void AudioPageController::seekPixel(qreal x, qreal width) {
  if (width <= 0) return;
  seekRatio(x / width);
}

}  // namespace vocalis::app
