# 外部组件目录

此目录在 Git 中只保存来源与许可材料。完整运行时、CUDA 库、模型、二进制及本机部署清单保持本地，不纳入版本控制。

日常使用请在组件管理显式选择已有 GPT-SoVITS 目录，参见 [本地 GPT-SoVITS 配置](../docs/local_gsv_sources.md)。下面的 GSV 目录和安装描述用于维护既有组件及开发夹具。

既有组件结构：

```text
tool/
  gsv/
    runtime/                     # Pro Plus / V4 与原 ASR 的独立环境
    GPT_SoVITS/                  # 四款共享底模、vocoder与必要训练/推理模块
    tools/asr/                   # 保留基础 ASR；不含UVR/独立降噪/音频切分入口
    gsv_profile.json             # vocalis-gsv-core-v1 严格身份，非用户手填状态
    bundles/official-v5-a3035089/ # V5 Dev / Turbo 独立源码与 Python 环境
  ffmpeg/                        # 导出处理组件，与 GSV 的 FFmpeg 分开
  licenses/
  component_sources.json         # 公开来源摘要，不是安装状态清单
```

自研 UI、任务管理、下载、适配和路径解析保留在 `voicepack_ui`、`voicepack_backend`。音频、标注、训练产物、缓存和任务日志写入用户项目或应用数据目录，不写入第三方源码目录。

恢复方式、固定修订、模型前提和未经验证的边界见 [第三方组件配置](../docs/third_party_setup.md)。不得仅删除本地 `tool` 后假定克隆源码就能推理。

启用统一 profile 时，新增 `gsv/runtime_selection.json` 和 `gsv/runtimes/unified-py312-cu128-v1/`（`runtime`、纯数据 `resources`、GSV 工具 `bin`）。四款和 ASR 通过同一解释器执行；上图原 runtime 保留回滚，算法源码仍按 bundle 定位。选择记录与应用固定清单不符即拒绝，不回退或恢复下载旧环境。激活后的旧写安装入口禁用；新机单环境发布包尚未制作，详见 [统一环境说明](../docs/gsv_unified_runtime.md)。

历史轻量安装集合包含 **V2 Pro Plus、V4、V5 Dev、V5 Turbo**。开发维护脚本 `install.bat` 保留该流程。原 8.84 GB 整合归档及对应裁剪清单用于重建历史夹具，日常登记本地来源无需运行这套流程。

`copy-gsv` 公开命令不再接受未裁剪的完整源，已有完整组件应使用统一安装器 `--source` 保护原目录后建立副本。V5历史公开命令需 `--yes` 且同样按四款集合安装。组件变更先隔离验证，经用户授权和备份后才应用；不靠改变精度、量化或迁移用户项目瘦身。本机验证不代表全新电脑安装已完成，激活统一profile后的写修复限制见上文。必要许可证继续保留，完整来源与验证限制见上述组件文档。
