"""服务侧头像源归一化（M4 settings.save.profile 的 replace 模式）。

把用户挑选的任意外部图片解码成受管理的小型方形 RGBA PNG，产出字节必须能通过
app_settings._validate_png（64–512 方形 RGB/RGBA，≤2MiB）。QtGui 只允许在函数内
惰性 import：服务进程禁 QtWidgets（协议 §3），模块 import 期也不得加载任何 GUI
绑定（tests/test_ipc_settings_ops.py 的子进程钉钉住这两条）。
"""

import stat as stat_module
from pathlib import Path

#: 源文件大小上限（设计值，测试钉住）；输出侧另有 _validate_png 的 2MiB 上限。
MAX_SOURCE_BYTES = 32 * 1024 * 1024
#: 解码前的像素总量上限，与 voicepack_ui/settings_window._read_image 同一防线，
#: 防止 32MiB 内的解压炸弹把常驻服务进程拖爆。
_MAX_SOURCE_PIXELS = 80_000_000
#: 方形边长范围，与 app_settings._validate_png 的 64–512 一致。
MIN_SIDE = 64
MAX_SIDE = 512


def normalize_avatar_png(source_path) -> bytes:
    """Decode one external image into a managed square RGBA PNG byte string."""
    from PySide6.QtCore import QBuffer, QIODevice, QSize, Qt
    from PySide6.QtGui import QImage, QImageReader

    path = Path(source_path)
    if path.is_symlink():
        raise ValueError("头像源文件不能是符号链接。")
    try:
        info = path.stat()
    except OSError as exc:
        raise ValueError("头像源文件无法读取：%s" % exc) from exc
    if not stat_module.S_ISREG(info.st_mode):
        raise ValueError("头像源文件必须是普通文件。")
    if info.st_size > MAX_SOURCE_BYTES:
        raise ValueError("图片超过32MB，请选择较小的图片。")

    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and size.width() * size.height() > _MAX_SOURCE_PIXELS:
        raise ValueError("图片像素过大，请选择不超过8000万像素的图片。")
    if size.isValid() and max(size.width(), size.height()) > 1600:
        # 1600 长边预缩放解码（与 settings_window._read_image 同款）：80MP 内的
        # 全解码也是数百 MB 瞬态峰值，常驻服务不付；个别插件不支持 setScaledSize
        # 时靠读后的 scaled 兜底。
        reader.setScaledSize(size.scaled(QSize(1600, 1600), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        detail = reader.errorString() or "不是受支持的图片格式"
        raise ValueError("头像图片无法解码：%s" % detail)
    if max(image.width(), image.height()) > 1600:
        image = image.scaled(1600, 1600, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)

    side = min(image.width(), image.height())
    if side < MIN_SIDE:
        raise ValueError("图片太小：头像至少需要 %d×%d 像素。" % (MIN_SIDE, MIN_SIDE))
    left = (image.width() - side) // 2
    top = (image.height() - side) // 2
    square = image.copy(left, top, side, side)
    if side > MAX_SIDE:
        square = square.scaled(MAX_SIDE, MAX_SIDE,
                               Qt.AspectRatioMode.IgnoreAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
    square = square.convertToFormat(QImage.Format.Format_RGBA8888)

    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise ValueError("头像 PNG 缓冲区打开失败。")
    if not square.save(buffer, "PNG"):
        raise ValueError("头像 PNG 编码失败。")
    return bytes(buffer.data())
