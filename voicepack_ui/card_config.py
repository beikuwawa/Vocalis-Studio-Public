"""Home-screen entries in the order shown by the approved sketch."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CardConfig:
    id: str
    title: str
    description: str
    icon: str


CARDS: tuple[CardConfig, ...] = (
    CardConfig("project", "项目制作", "创建并管理语音包项目", "folder"),
    CardConfig("tools", "工具调用", "导入音频，逐槽编辑与导出", "sliders"),
    CardConfig("voice", "语音配置", "语音参数配置将在后续阶段开放", "waveform"),
    CardConfig("settings", "设置", "编辑本机个人资料与主页链接", "gear"),
)
