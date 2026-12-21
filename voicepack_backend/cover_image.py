"""项目封面的服务侧归一化与读回校验（对齐 AimerWT 的封面数据约定，代码自有）。

参考实现的约定（只读对照，GPL 源码一行不搬）：封面**复制进项目**、元数据只存
项目内相对路径、导入时**真解码校验**（拒绝只改后缀冒充）、缺图只降级不报错。

纪律与 avatar_image 同一条：QtGui 只在函数内惰性 import（服务进程禁 QtWidgets，
import 期不得加载任何 GUI 绑定，tests/test_ipc_project_ops.py 的子进程钉住）。
"""

import hashlib
import stat as stat_module
from pathlib import Path

#: 源文件大小上限（与头像同一防线）；输出侧另有 MAX_OUTPUT_BYTES。
MAX_SOURCE_BYTES = 32 * 1024 * 1024
#: 解码前的像素总量上限，防解压炸弹把常驻服务拖爆（同 avatar_image）。
_MAX_SOURCE_PIXELS = 80_000_000
#: 封面保留长宽比（不裁方），长边压到该值以内：列表缩略图只用 30–56px，
#: 512 足够未来的大图视图，且 PNG 体积可控。
MAX_LONG_SIDE = 512
#: 最小可辨识度：短边低于 32px 的图当无效拒绝（AimerWT 也是缺图降级而非硬报错）。
MIN_SHORT_SIDE = 32
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
#: 只接受这三种真实编码；后缀白名单不能代替解码（冒充件就是靠这一步挡掉的）。
ACCEPTED_FORMATS = frozenset({"PNG", "JPG", "JPEG", "WEBP"})
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
#: 项目内固定文件名：封面跟着描述符所在的那一侧，两套布局各自自洽。
#: 不进资源地址表（那张表只管说话人/音频/模型/台词等权威记录）。
COVER_RELATIVE_PATH = "info/cover.png"
#: 旧版布局（描述符在根目录）的封面位置。
COVER_LEGACY_RELATIVE_PATH = "cover.png"


def normalize_cover_png(source_path, *, crop=None) -> bytes:
    """把用户挑的外部图片归一化成受管理的封面 PNG 字节。

    抛 ValueError（中文诊断，服务层映射成稳定码）：符号链接、非普通文件、超限、
    解不开、格式不在白名单、太小、编码失败、输出超上限。
    """
    from PySide6.QtCore import QBuffer, QIODevice, QSize, Qt
    from PySide6.QtGui import QImageReader

    if crop is not None:
        if not isinstance(crop, dict):
            raise ValueError("封面裁切参数无效。")
        x, y, zoom = (crop.get(key) for key in ("x", "y", "zoom"))
        if any(type(n) not in (int, float) for n in (x, y, zoom)):
            raise ValueError("封面裁切参数无效。")
        if not 0 <= x <= 1 or not 0 <= y <= 1 or not 1 <= zoom <= 3:
            raise ValueError("封面裁切超出图片范围。")

    path = Path(source_path)
    if path.is_symlink():
        raise ValueError("封面图片不能是符号链接。")
    try:
        info = path.stat()
    except OSError as exc:
        raise ValueError("封面图片无法读取：%s" % exc) from exc
    if not stat_module.S_ISREG(info.st_mode):
        raise ValueError("封面图片必须是普通文件。")
    if info.st_size > MAX_SOURCE_BYTES:
        raise ValueError("封面图片超过 32MB，请选择较小的图片。")

    reader = QImageReader(str(path))
    if reader.format().data().decode("ascii", "replace").upper() not in ACCEPTED_FORMATS:
        raise ValueError("封面只支持 PNG、JPG、JPEG 或 WEBP 图片。")
    reader.setAutoTransform(True)
    size = reader.size()
    if not size.isValid() or size.width() <= 0 or size.height() <= 0:
        raise ValueError("封面图片尺寸无法识别。")
    if size.width() * size.height() > _MAX_SOURCE_PIXELS:
        raise ValueError("封面图片像素过大，请选择不超过 8000 万像素的图片。")
    if min(size.width(), size.height()) < MIN_SHORT_SIDE:
        raise ValueError("封面图片太小，短边至少 %d 像素。" % MIN_SHORT_SIDE)
    if max(size.width(), size.height()) > MAX_LONG_SIDE:
        # 长边预缩放解码：全量解码 8000 万像素是数百 MB 瞬态峰值，常驻服务不付。
        reader.setScaledSize(size.scaled(QSize(MAX_LONG_SIDE, MAX_LONG_SIDE),
                                         Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError("封面图片无法解码：%s" % (reader.errorString() or "不是受支持的图片"))
    if max(image.width(), image.height()) > MAX_LONG_SIDE:
        image = image.scaled(MAX_LONG_SIDE, MAX_LONG_SIDE,
                             Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    if min(image.width(), image.height()) < MIN_SHORT_SIDE:
        raise ValueError("封面图片太小，短边至少 %d 像素。" % MIN_SHORT_SIDE)

    if crop is not None:
        # Measure against the exact aspect ratio using whole output pixels.
        units = int(min(image.width() / 8, image.height() / 5) / zoom)
        width, height = units * 8, units * 5
        if min(width, height) < MIN_SHORT_SIDE:
            raise ValueError("裁切后的封面过小，请减小缩放。")
        left = round((image.width() - width) * x)
        top = round((image.height() - height) * y)
        image = image.copy(left, top, width, height)

    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise ValueError("封面图片缓冲区打开失败。")
    if not image.save(buffer, "PNG"):
        raise ValueError("封面图片编码失败。")
    data = bytes(buffer.data())
    if len(data) > MAX_OUTPUT_BYTES:
        raise ValueError("封面图片太大（压缩后超过 2MB），请换一张更简单的图。")
    return data


def cover_file_ok(candidate) -> bool:
    """读回校验：存在、普通文件、非符号链接、真是 PNG。

    列表每行都会问一次，所以只查文件头不解码。任何一条不满足就当作「没有封面」，
    界面回退到占位徽标——缺封面不是错误（对齐参考实现的 cover_missing 只警告）。
    """
    path = Path(candidate)
    try:
        if path.is_symlink():
            return False
        info = path.stat()
        if not stat_module.S_ISREG(info.st_mode) or info.st_size <= 0:
            return False
        with path.open("rb") as handle:
            return handle.read(len(PNG_SIGNATURE)) == PNG_SIGNATURE
    except OSError:
        return False


def cover_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
