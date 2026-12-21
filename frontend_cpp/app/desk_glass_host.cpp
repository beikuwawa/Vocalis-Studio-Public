#ifdef _WIN32
#include <unknwn.h>
#include <d2d1effects.h>
#include <DispatcherQueue.h>
#include <dwmapi.h>
#include <windows.graphics.effects.interop.h>
#include <windows.ui.composition.interop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Effects.h>
#include <winrt/Windows.System.h>
#include <winrt/Windows.UI.Composition.Desktop.h>
#include <winrt/Windows.UI.Composition.h>
#endif

#include "app/desk_glass_host.h"

#include <QEvent>
#include <QPlatformSurfaceEvent>
#include <QSurfaceFormat>

#ifdef Q_OS_WIN
#include <QSettings>
#include <QDebug>
#endif

namespace vocalis::app {
namespace {

#ifdef Q_OS_WIN
namespace comp = winrt::Windows::UI::Composition;
namespace graphics = winrt::Windows::Graphics::Effects;
namespace effectsAbi = ABI::Windows::Graphics::Effects;
namespace systemWinrt = winrt::Windows::System;

// The public D2D interop graph keeps the blur in the desktop compositor.
// Neither Qt nor the application receives the pixels behind the window.
struct DeskBlurEffect : winrt::implements<DeskBlurEffect, graphics::IGraphicsEffect,
    graphics::IGraphicsEffectSource, effectsAbi::IGraphicsEffectD2D1Interop> {
  explicit DeskBlurEffect(graphics::IGraphicsEffectSource const &source) : input_(source) {}
  winrt::hstring Name() const { return name_; }
  void Name(winrt::hstring const &name) { name_ = name; }
  HRESULT STDMETHODCALLTYPE GetEffectId(GUID *id) noexcept override {
    if (!id) return E_POINTER;
    *id = CLSID_D2D1GaussianBlur;
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE GetSourceCount(UINT *count) noexcept override {
    if (!count) return E_POINTER;
    *count = 1;
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE GetSource(UINT index, effectsAbi::IGraphicsEffectSource **source) noexcept override {
    if (!source) return E_POINTER;
    *source = nullptr;
    if (index != 0) return E_INVALIDARG;
    return winrt::get_unknown(input_)->QueryInterface(IID_PPV_ARGS(source));
  }
  HRESULT STDMETHODCALLTYPE GetPropertyCount(UINT *count) noexcept override {
    if (!count) return E_POINTER;
    *count = 3;
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE GetProperty(UINT index, ABI::Windows::Foundation::IPropertyValue **value) noexcept override {
    if (!value) return E_POINTER;
    *value = nullptr;
    using winrt::Windows::Foundation::PropertyValue;
    try {
      winrt::Windows::Foundation::IInspectable property{nullptr};
      switch (index) {
      case D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION: property = PropertyValue::CreateSingle(16.0f); break;
      case D2D1_GAUSSIANBLUR_PROP_OPTIMIZATION: property = PropertyValue::CreateUInt32(D2D1_GAUSSIANBLUR_OPTIMIZATION_BALANCED); break;
      case D2D1_GAUSSIANBLUR_PROP_BORDER_MODE: property = PropertyValue::CreateUInt32(D2D1_BORDER_MODE_HARD); break;
      default: return E_INVALIDARG;
      }
      return winrt::get_unknown(property)->QueryInterface(IID_PPV_ARGS(value));
    } catch (...) {
      return winrt::to_hresult();
    }
  }
  HRESULT STDMETHODCALLTYPE GetNamedPropertyMapping(LPCWSTR name, UINT *index,
      effectsAbi::GRAPHICS_EFFECT_PROPERTY_MAPPING *mapping) noexcept override {
    if (!name || !index || !mapping) return E_POINTER;
    if (!_wcsicmp(name, L"BlurAmount")) *index = D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION;
    else if (!_wcsicmp(name, L"Optimization")) *index = D2D1_GAUSSIANBLUR_PROP_OPTIMIZATION;
    else if (!_wcsicmp(name, L"BorderMode")) *index = D2D1_GAUSSIANBLUR_PROP_BORDER_MODE;
    else return E_INVALIDARG;
    *mapping = effectsAbi::GRAPHICS_EFFECT_PROPERTY_MAPPING_DIRECT;
    return S_OK;
  }
 private:
  graphics::IGraphicsEffectSource input_;
  winrt::hstring name_{L"DeskBlur"};
};

bool desktopAcrylicAllowed() {
  BOOL composition = FALSE;
  HIGHCONTRASTW contrast{};
  contrast.cbSize = sizeof(contrast);
  if (FAILED(DwmIsCompositionEnabled(&composition)) || !composition ||
      !SystemParametersInfoW(SPI_GETHIGHCONTRAST, sizeof(contrast), &contrast, 0) ||
      (contrast.dwFlags & HCF_HIGHCONTRASTON))
    return false;
  const QSettings personalize(
      QStringLiteral("HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"),
      QSettings::NativeFormat);
  return personalize.value(QStringLiteral("EnableTransparency"), 1).toBool();
}

void removeAcrylic(HWND target) {
  const BOOL off = FALSE;
  DwmSetWindowAttribute(target, DWMWA_USE_HOSTBACKDROPBRUSH, &off, sizeof(off));
  const COLORREF defaultBorder = DWMWA_COLOR_DEFAULT;
  DwmSetWindowAttribute(target, DWMWA_BORDER_COLOR, &defaultBorder, sizeof(defaultBorder));
}
#endif

}  // namespace

struct DeskBackdropScene {
#ifdef Q_OS_WIN
  systemWinrt::DispatcherQueueController ownedQueue{nullptr};
  comp::Compositor compositor{nullptr};
  comp::Desktop::DesktopWindowTarget target{nullptr};
  comp::SpriteVisual panel{nullptr};
  comp::CompositionRoundedRectangleGeometry outline{nullptr};

  explicit DeskBackdropScene(HWND hwnd) {
    if (!systemWinrt::DispatcherQueue::GetForCurrentThread()) {
      DispatcherQueueOptions options{sizeof(DispatcherQueueOptions), DQTYPE_THREAD_CURRENT, DQTAT_COM_NONE};
      winrt::check_hresult(CreateDispatcherQueueController(options,
          reinterpret_cast<PDISPATCHERQUEUECONTROLLER *>(winrt::put_abi(ownedQueue))));
    }
    compositor = comp::Compositor();
    using Interop = ABI::Windows::UI::Composition::Desktop::ICompositorDesktopInterop;
    // Qt's premultiplied D3D11 visual owns the top slot on this HWND.
    winrt::check_hresult(compositor.as<Interop>()->CreateDesktopWindowTarget(hwnd, FALSE,
        reinterpret_cast<ABI::Windows::UI::Composition::Desktop::IDesktopWindowTarget **>(winrt::put_abi(target))));
    auto input = comp::CompositionEffectSourceParameter(L"BehindDesk");
    auto graph = winrt::make<DeskBlurEffect>(input);
    auto brush = compositor.CreateEffectFactory(graph).CreateBrush();
    brush.SetSourceParameter(L"BehindDesk", compositor.CreateHostBackdropBrush());
    panel = compositor.CreateSpriteVisual();
    panel.Brush(brush);
    panel.Opacity(0.0f);
    outline = compositor.CreateRoundedRectangleGeometry();
    panel.Clip(compositor.CreateGeometricClip(outline));
    target.Root(panel);
  }
#endif
};

DeskGlassHost::DeskGlassHost(QObject *parent) : QObject(parent) {}

DeskGlassHost::~DeskGlassHost() { detach(); }

void DeskGlassHost::detach() {
  QObject::disconnect(destroyedConnection_);
  QObject::disconnect(frameConnection_);
  scene_.reset();
  if (window_) {
    window_->removeEventFilter(this);
#ifdef Q_OS_WIN
    if (styledWindow_ && window_->handle() && window_->winId() == styledWindow_)
      removeAcrylic(reinterpret_cast<HWND>(styledWindow_));
    if (clippedWindow_ && window_->handle() && window_->winId() == clippedWindow_)
      SetWindowRgn(reinterpret_cast<HWND>(clippedWindow_), nullptr, TRUE);
#endif
  }
  styledWindow_ = 0;
  clippedWindow_ = 0;
  invalidateOutline();
  window_.clear();
}

void DeskGlassHost::setWindow(QQuickWindow *window) {
  if (window_ == window)
    return;
  detach();
  setBackdropActive(false);
  window_ = window;
  if (window_) {
    // The Quick scene needs a transparent buffer above DWM. Do not create an
    // HWND merely because QML has instantiated the initially hidden tool.
    if (!window_->handle() && window_->format().alphaBufferSize() < 8) {
      QSurfaceFormat format = window_->format();
      format.setAlphaBufferSize(8);
      window_->setFormat(format);
    }
    window_->installEventFilter(this);
    frameConnection_ = connect(window_, &QQuickWindow::afterAnimating, this, &DeskGlassHost::applyOutline);
    destroyedConnection_ = connect(window_, &QObject::destroyed, this, [this] {
      scene_.reset();
      styledWindow_ = 0;
      clippedWindow_ = 0;
      window_.clear();
      setBackdropActive(false);
      emit windowChanged();
    });
    scheduleApply();
  }
  emit windowChanged();
}

void DeskGlassHost::setOutlineItem(QQuickItem *item) {
  if (outlineItem_ == item)
    return;
  if (outlineItem_)
    disconnect(outlineItem_, nullptr, this, nullptr);
  outlineItem_ = item;
  if (item) {
    for (auto signal : {&QQuickItem::xChanged, &QQuickItem::yChanged, &QQuickItem::widthChanged,
                        &QQuickItem::heightChanged, &QQuickItem::scaleChanged, &QQuickItem::opacityChanged})
      connect(item, signal, this, &DeskGlassHost::invalidateOutline);
  }
  invalidateOutline();
  emit outlineItemChanged();
}

void DeskGlassHost::prepareToShow() {
  if (!window_ || !outlineItem_)
    return;
  window_->create();
  invalidateOutline();
  applyOutline();
  apply();
}

void DeskGlassHost::applyOutline() {
#ifdef Q_OS_WIN
  if (!outlineDirty_ || !window_ || !outlineItem_ || !window_->handle())
    return;
  const WId id = window_->winId();
  const auto hwnd = reinterpret_cast<HWND>(id);
  POINT clientOrigin{};
  RECT windowRect{};
  if (!ClientToScreen(hwnd, &clientOrigin) || !GetWindowRect(hwnd, &windowRect))
    return;

  QRect bounds;
  int diameter = 0;
  if (outlineItem_->opacity() > 0) {
    const QRectF scene = outlineItem_->mapRectToScene(outlineItem_->boundingRect());
    const qreal dpr = window_->devicePixelRatio();
    const int left = qRound(scene.left() * dpr), top = qRound(scene.top() * dpr);
    bounds = QRect(left, top, qRound(scene.right() * dpr) - left, qRound(scene.bottom() * dpr) - top);
    bounds.translate(clientOrigin.x - windowRect.left, clientOrigin.y - windowRect.top);
    diameter = qRound(2 * cornerRadius() * outlineItem_->scale() * dpr);
  }
  const qreal opacity = outlineItem_->opacity();
  if (clippedWindow_ == id && bounds == lastBounds_ && diameter == lastDiameter_ && opacity == lastOpacity_) {
    outlineDirty_ = false;
    return;
  }

  if (scene_) {
    try {
      const float width = static_cast<float>(bounds.width());
      const float height = static_cast<float>(bounds.height());
      const float radius = static_cast<float>(diameter) / 2.0f;
      scene_->panel.Offset({float(bounds.x() - (clientOrigin.x - windowRect.left)),
                            float(bounds.y() - (clientOrigin.y - windowRect.top)), 0.0f});
      scene_->panel.Size({width, height});
      scene_->outline.Size({width, height});
      scene_->outline.CornerRadius({radius, radius});
      scene_->panel.Opacity(static_cast<float>(opacity));
    } catch (const winrt::hresult_error &error) {
      qWarning("Audio desk backdrop lost: 0x%08lx", static_cast<unsigned long>(error.code().value));
      scene_.reset();
      removeAcrylic(hwnd);
      styledWindow_ = 0;
      setBackdropActive(false);
    }
  }
  if (clippedWindow_ != id || bounds != lastBounds_ || diameter != lastDiameter_) {
    HRGN region = bounds.isEmpty() ? CreateRectRgn(0, 0, 0, 0) :
        CreateRoundRectRgn(bounds.x(), bounds.y(), bounds.x() + bounds.width() + 1,
                           bounds.y() + bounds.height() + 1, diameter, diameter);
    if (!region)
      return;
    if (!SetWindowRgn(hwnd, region, TRUE)) {
      DeleteObject(region);
      return;
    }
  }
  // Windows owns region on success. An unchanged frame never rebuilds it.
  clippedWindow_ = id;
  lastBounds_ = bounds;
  lastDiameter_ = diameter;
  lastOpacity_ = opacity;
  outlineDirty_ = false;
#endif
}

void DeskGlassHost::setBackdropActive(bool active) {
  if (backdropActive_ != active) {
    backdropActive_ = active;
    emit nativeBackdropActiveChanged();
  }
}

void DeskGlassHost::scheduleApply() {
  if (applyPending_)
    return;
  applyPending_ = true;
  QMetaObject::invokeMethod(this, [this] {
    applyPending_ = false;
    apply();
  }, Qt::QueuedConnection);
}

bool DeskGlassHost::eventFilter(QObject *watched, QEvent *event) {
  if (watched == window_) {
    if (event->type() == QEvent::PlatformSurface) {
      const auto *surface = static_cast<QPlatformSurfaceEvent *>(event);
      if (surface->surfaceEventType() == QPlatformSurfaceEvent::SurfaceCreated)
        scheduleApply();
      else {
        // Attributes belong to the disappearing HWND and are released with it.
        scene_.reset();
        styledWindow_ = 0;
        clippedWindow_ = 0;
        invalidateOutline();
        setBackdropActive(false);
      }
    } else if (event->type() == QEvent::DevicePixelRatioChange || event->type() == QEvent::Resize) {
      invalidateOutline();
    } else if (event->type() == QEvent::Show || event->type() == QEvent::ThemeChange ||
               event->type() == QEvent::ApplicationPaletteChange) {
      scheduleApply();
    }
  }
  return QObject::eventFilter(watched, event);
}

void DeskGlassHost::apply() {
#ifdef Q_OS_WIN
  if (!window_ || !window_->handle())
    return;
  const WId id = window_->winId();
  auto target = reinterpret_cast<HWND>(id);
  if (!desktopAcrylicAllowed()) {
    scene_.reset();
    if (styledWindow_ == id)
      removeAcrylic(target);
    styledWindow_ = 0;
    setBackdropActive(false);
    return;
  }
  if (styledWindow_ == id && scene_) return;
  try {
    const BOOL allowHostBrush = TRUE;
    winrt::check_hresult(DwmSetWindowAttribute(target, DWMWA_USE_HOSTBACKDROPBRUSH, &allowHostBrush, sizeof(allowHostBrush)));
    scene_ = std::make_unique<DeskBackdropScene>(target);
    const COLORREF noSystemBorder = DWMWA_COLOR_NONE;
    DwmSetWindowAttribute(target, DWMWA_BORDER_COLOR, &noSystemBorder, sizeof(noSystemBorder));
    styledWindow_ = id;
    clippedWindow_ = 0;
    invalidateOutline();
    setBackdropActive(true);
    applyOutline();
  } catch (const winrt::hresult_error &error) {
    qWarning("Audio desk host backdrop unavailable: 0x%08lx (%ls)", static_cast<unsigned long>(error.code().value), error.message().c_str());
    scene_.reset();
    removeAcrylic(target);
    styledWindow_ = 0;
    setBackdropActive(false);
  }
#endif
}

}  // namespace vocalis::app
