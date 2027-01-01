<p align="center">
  <img src="docs/vocalis.png" width="116" height="116" alt="Vocalis Studio 图标">
</p>

<h1 align="center">Vocalis Studio</h1>
<p align="center"><strong>简化你制作流程的战争雷霆语音包制作平台</strong></p>
<p align="center">
  <a href="https://github.com/beikuwawa/Vocalis-Studio-Public/releases/tag/v1-build.132">下载 Windows 测试版</a> ·
  <a href="#第一次导出一句语音">快速上手</a> ·
  <a href="https://github.com/beikuwawa/Vocalis-Studio-Public/releases/download/v1-build.132/Vocalis-Studio-Guide-zh-CN.html">离线使用说明</a> ·
  <a href="https://github.com/beikuwawa/Vocalis-Studio-Public/issues">反馈问题</a>
</p>

Vocalis Studio 把游戏里的语音按触发场景排好。比如炮兵回复「明白」有三个位置，你可以听一遍两段录音，剪掉开头的空白，再用「组内分配 → 只补空」补上第三个位置。**已有录音就能开始，无需训练模型。**

![陆战语音工作台。左侧按车组和无线电分类，中间选择炮兵的「明白」，右侧查看三条音轨和选区工具。](docs/workbench.png)

> **公开测试版 · ver 1（build 132）**　打开[预发布下载页](https://github.com/beikuwawa/Vocalis-Studio-Public/releases/tag/v1-build.132)，在 Assets 下下载 Windows 程序和图文手册。无需登录 GitHub。

本版修复了 GPT-SoVITS 与项目分盘时的语言资源定位问题。如果训练已完成，只有权重复核失败，请在原项目、原说话人的「任务状态与日志」选中该任务，点击「仅复核权重」。保留原始检查点、导出权重和任务记录，验证通过后即可使用模型，无需重新训练。[适用条件与操作说明](docs/local_gsv_sources.md#训练结束后仅复核权重)

## 第一次导出一句语音

1. **准备程序。** 使用 Windows 10 或 11 x64，安装 [Microsoft Visual C++ v14 x64 运行库](https://aka.ms/vc14/vc_redist.x64.exe)。在 [Releases](https://github.com/beikuwawa/Vocalis-Studio-Public/releases/tag/v1-build.132) 中选择标有 **Pre-release** 的测试版，下载 Windows 程序 `Vocalis-Studio-ver-1.exe` 和图文手册 `Vocalis-Studio-Guide-zh-CN.html`。运行便携版无需另装 Python 或下载源码。
2. **打开工作台。** 把 EXE 放到可写的独立文件夹，双击并确认首次安装。在首页「工具调用」中点「打开工具总览 → 语音工作台」，新建陆战项目，制作范围可先只选「车组」。
3. **拖入并试听。** 在炮兵分类 `artillery` 搜索 `understood`，选择「明白」。把一段 WAV 拖到 v1，点开波形试听。要去掉前后空白，框选想留下的部分，点「保留选区」。
4. **导出 WAV。** 点这一行的「导出」，再点「打开成品」。这条录音会按游戏使用的名字保存到项目下的 `导出成品/车组/artillery/`。

想跟着截图练习，可以直接双击下载的 HTML。程序首次解包后，运行目录里也有这份说明。第二课用三条车组录音演示怎样构建 Bank。

## 选择适合你的做法

| 你手上有 | 从哪里开始 | 可以做什么 |
| --- | --- | --- |
| 录音、其他工具生成的 WAV | 工具调用 → 语音工作台 | 试听、剪辑、分配和导出。长录音可在音频调度台分段暂存，再拖回目标音轨。 |
| 台词、说话人或已有模型 | 项目制作 → 新建项目 | 按说话人准备台词、模型和参考音频，生成后在音轨上调整。 |
| 旧语音包的音频目录 | 工具调用 → 语音包更新 | 选择新版 FMOD 工程，核对可以沿用的录音，手动确认对应关系或补做缺项。 |

### 项目制作 · Vocalis 适配台词表

普通陆战项目可以在新建向导第 4 步导入 [Vocalis 适配台词表](voicepack_ui/assets/Vocalis%20适配台词表_陆战.xlsx)。在「分类导航」B6 起填写说话人，分类页 C 列写台词，D 列写注释，E 列选说话人。请保留触发键，旧表无需改名。

还没准备好可以选「尚未制作台词」，之后再到「项目概览 → 项目设置 → 台词表」导入。普通空战项目提供中文、日语、英语和俄语（Русский）四套默认台词，各语种的编辑、音轨与成品分别保存。选俄语时可导入自己的录音、编辑并导出，当前 GPT-SoVITS 不支持俄语合成。

### 需要用模型生成语音时

在「设置 → 工具与组件」检测已解压的[本地 GPT-SoVITS](docs/local_gsv_sources.md)。按说话人选择兼容的版本、模型组合和参考卡，先试听一句。已有模型可以直接配置。想自行训练，再从工作流准备数据、打标、校对和格式化，分别训练 SoVITS 和 GPT。

**可选下载**　[Vocalis Studio 0.04 离线组件合集（Windows x64，百度网盘）](https://pan.baidu.com/s/1KqwU5eO8_VpyHafdWF9dPg?pwd=jkjd)，提取码 `jkjd`。只剪辑或导出已有 WAV 可以跳过。合集沿用 0.04 版，未逐项验证与 build 132 的兼容性。

语音识别、离线翻译和 W.A.V.E. Remix 需要另外准备对应组件。若拿到组件合集，先解开外层，再从「设置 → 工具与组件 → 组件安装」导入所需的组件包。

## 从 WAV 到游戏里的 Bank

**导出**得到逐条 WAV。**构建**把音频打成游戏读取的 Bank 文件，需要另备匹配的 FMOD Studio 和可写的游戏声音工程副本（`.fspro`）。只剪辑和导出 WAV 时可以先不装 FMOD。

- 在「产物审计」核对已经导出的文件和缺项。
- 进「校对与打包」关联工程。空战在构建页点「预览空战分配」，核对后确认，陆战按选中的车组、无线电范围构建。
- 点「构建 Bank」，成功后点「打开 Bank 目录」查看结果。未找到静态接线的 VWS 素材仍需进游戏核对触发情况。

## 更新与反馈

正常退出旧版，保留 `VocalisStudio`、`user_data`、项目和外部素材。按发行说明确认支持的旧版本，把新 EXE 放在原程序目录旁运行。更新时若提示全新安装，请先取消并核对位置。程序不会自动下载安装更新。

**ver 1 测试版**暂未开放视频裁剪、音乐包制作和 aimerwt 适配。遇到问题请在 [Issues](https://github.com/beikuwawa/Vocalis-Studio-Public/issues) 写明版本、操作步骤、预期结果和错误原文。请隐去账号、本机路径和凭据，勿上传私人录音、模型或游戏文件。

## 核心开发贡献 / Core Contributors

Vocalis Studio 的发展离不开每一位开发者的投入。以下记录早期核心开发者在项目架构演进、界面设计及功能完善中的重要贡献。

### [Diderde](https://github.com/Diderde)
**原生前端架构与核心功能开发**

推动项目由 Python Widgets 向 C++ / Qt Quick / QML 原生前端迁移，参与构建前后端通信架构、工具工作台整合、性能优化与程序稳定性改进。同时为训练工作流、媒体处理及安装恢复等功能提供了重要的开发支持。

### [Henriette-0416](https://github.com/Henriette-0416)
**界面设计与交互开发**

参与 Vocalis Studio 整体界面的重新设计，完善首页、项目管理、模型训练、空陆战制作及设置等页面的视觉与交互体系，并参与多说话人复用功能的整合、界面适配与回归测试。

感谢两位开发者在项目早期建设中的长期投入。他们的贡献是 Vocalis Studio 发展历程中不可或缺的一部分。

## 开发与许可

- [开发指南](docs/development.md) · [Qt 原生前端构建](docs/native_frontend.md) · [音轨与导出](docs/audio_export_workflow.md) · [项目存储](docs/project_storage_compact.md) · [协作约定](AGENTS.md)
- 本体自研代码采用 [GNU GPL v3.0 only](LICENSE)。Copyright © 2026 Vocalis Studio 贡献者。保留各文件原作者署名。可在「设置 → 关于 → 开源许可证」离线查看全文。
- 对应版本的本体与运行库源码分开提供。命令行 FFmpeg 的源码和重建材料随程序解包。独立组件、外部模型、第三方素材和 W.A.V.E. Remix 分别遵循各自许可。详见[第三方声明](THIRD_PARTY_NOTICES.md)和[运行库清单](packaging/licenses/RUNTIME-NOTICES.md)。
