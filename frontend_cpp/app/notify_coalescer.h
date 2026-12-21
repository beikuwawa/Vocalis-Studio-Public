// 通知合并器：`Qt.callLater` 的 C++ 等价物。
// 实测（verification/qml_calllater_probe.py，Qt 6.7.3）：一次事件循环内排 5 次，
// 只有传「同一函数引用」才合并成 1 次（same_fn=1 / bound_fn=5 / inline_arrow=5）。
// 因此高频更新在 C++ 侧合并：属性值立即更新，变更信号按事件循环轮次合并成一次，
// 下游绑定每轮只被加热一次。
#pragma once

#include <QObject>
#include <QTimer>

namespace vocalis::app {

class NotifyCoalescer : public QObject {
  Q_OBJECT

 public:
  enum Flag { State = 1, Busy = 2, Derived = 4, Error = 8, Accent = 16 };

  explicit NotifyCoalescer(QObject* parent = nullptr);

  // 记录待发的信号类别；本轮已排队则只累加标记，不再排第二次。
  void request(int flags);
  int pendingFlags() const { return flags_; }

 signals:
  void fire(int flags);

 private:
  void flush();

  QTimer timer_;
  int flags_ = 0;
};

}  // namespace vocalis::app
