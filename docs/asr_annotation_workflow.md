# ASR 与原生标注校对

更新日期：2026-09-30。标注按项目及稳定说话人 ID 隔离；原音频和外部 `.list` 不改写。GSV 格式化与训练的既有接口见 [开发指南](development.md)。

## 操作与文件

工作区的 ASR 引擎、尺寸、语种、设备、精度和 GPU 卡号按说话人保存，切换 Faster-Whisper／FunASR 时分别保留各引擎参数，重新打开项目会恢复。新增下拉框都使用 `ScrollSafeComboBox`，聚焦或未聚焦时滚轮滚动工作区，不改当前选择。模型目录由应用共享配置引用，不为每个项目复制模型；本地缺文件或不兼容的路线由后台预检阻止，UI 不导入识别 SDK，也不自动下载模型。

已有外部标注首次导入时，先确认来源标签对应当前说话人。多个来源标签必须明确选择一个，不能把多个说话人合并为一个。确认后把内容存为项目内的标注版本；音频继续使用只读路径引用。

ASR 逐项结果与人工校对都使用以下结构：

| 路径 | 内容 |
| --- | --- |
| `speakers/<id>/dataset/annotations/<revision>/annotations.list` | 成功且文本非空的 UTF-8 四列条目；ASR 使用绝对音频路径和稳定说话人 ID，外部导入保留原四字段并在元数据保存归属映射 |
| 同目录 `metadata.json` | 项目/说话人归属、父版本、来源任务、逐项状态、原音频身份和数量统计 |
| `speakers/<id>/dataset/annotations/index.json` | 候选版本及当前 active revision |

每次保存创建新的不可变目录。旧版本、外部源标注和音频保留；“另存为 .list”从已保存版本导出副本，不能覆盖私有版本、原外部标注或音频。导出尚未采用的候选不会顺带改变当前标注；有未保存修改时先创建新版本。列表只包含成功项，失败、未处理和跳过项仍保存在 metadata 中，不以空文本伪装成功。

ASR 元数据保存冻结的来源 `audio_dir`。采用候选同时回填该目录和 `.list`；运行期间用户改选的其他目录不能按同名文件替换原识别音频。旧元数据没有目录时使用四列标注中的绝对音频路径，不继承当前目录。校对保存继承来源和任务信息，独立记录逐条校对状态与未校对数。

校对窗口固定打开时的项目、说话人和标注版本。工作区切换说话人不会改换该窗口的归属。窗口提供搜索、全部/未校对/失败筛选、前后条、文本编辑、逐条“已校对”和音频试听；音频路径、语种、来源标签、原音频 SHA256 与错误原因只读。修改文本会撤销该条“已校对”标记，需要重新勾选。跳过项不能改成可训练文本。识别语种与项目不一致的失败项保持只读，明确提示按项目制作语种重新识别，不自动改写语种或伪装成功。

仍有失败或未处理项时，保存为当前标注需要明确确认只采用成功项。没有任何成功文本时不能成为当前训练标注。关闭有修改的窗口时选择保存、丢弃或取消；保存失败或版本冲突时保留修改并保持窗口打开。

## 版本冲突与接口

`voicepack_backend.annotations` 使用 Python 3.9 标准库，不导入识别模型。`AnnotationStore(project_path, speaker_id, project_id=None)` 核对项目及说话人归属。

| API | 作用 |
| --- | --- |
| `current_revision()` | 返回当前 active revision ID |
| `read_revision(revision=None)` | 返回版本、当前 active ID、路径、统计及逐项 rows |
| `save_revision(rows, expected_revision=..., base_revision=..., allow_partial=False, ...)` | 核对 active ID 后创建新版本；父版本可为尚未采用的候选 |
| `import_list(..., confirmed_mapping=True, source_labels=[一个标签], expected_revision=...)` | 明确归属后导入外部副本 |
| `activate_revision(..., expected_revision=..., confirmed_partial=False)` | 明确采用已有候选；部分结果须确认 |
| `export_list(destination, revision=None)` | 原子写出成功条目的副本 |

窗口打开时分别冻结 `expected_revision=record['active_revision']` 和 `base_revision=record['revision']`。另一窗口改变当前 active revision 后，原窗口保存会抛出 `AnnotationConflict`，不覆盖另一处的结果，也不丢弃本地修改。编辑候选时，新版本的父版本仍是该候选。

原生 UI 接口：

```python
AnnotationEditorDialog(project_path, speaker_id, revision=None,
                       *, parent=None, ffmpeg_path=None, store=None)
```

`revision` 可为 ID 或 `read_revision` 返回的字典。信号 `saved(dict)` 传递新版本记录，`dirtyChanged(bool)` 提供编辑状态；`dirty` 属性、`save_revision()` 和 `confirm_close()` 可供应用协调器使用。宿主统一确认全部窗口并保存草稿后，可调用 `finish_confirmed_close()` 完成关闭，避免再次询问；普通 `.close()`／`.reject()` 仍自行确认。窗口不直接修改训练草稿。外部首次导入可用 `AnnotationEditorDialog.from_external_list(...)`；取消返回 `None`。

## 音频试听

`AudioPlayer` 使用 `QMediaPlayer` 与 `QAudioOutput`，支持播放/暂停、停止、重播和定位。停止、切换和关闭统一暂停后清空播放源，避开本机 Qt 6.7.3 在立即重播后的 native stop 卡死；停止按钮重新异步加载原 URL 保持可重播。原生解码失败时，使用路径解析器提供的内置 `tool/gsv/runtime/ffmpeg.exe`，由 `QProcess` 异步创建系统临时目录下的 44.1 kHz PCM16 WAV。转换只用于试听，不替换训练音频、不生成切片，也不写回原文件。

切换条目或关闭窗口会终止本次未完成的转换；旧转换回调不会替换当前条目。关闭播放器或切换条目后清理临时副本。Windows 上 Qt 解码器可能延后释放 WAV 句柄，因此清理使用异步重试，不阻塞 UI。缺少 QtMultimedia、FFmpeg 或无法解码时显示具体错误。

## 验证边界

识别、模型加载、试听及格式化必须在目标机器使用已部署组件和有权使用的素材分别验收。单元测试中的替身和离屏窗口检查不作为真实模型、人工听音或 Windows 显示缩放验收。

维护者历史音频、截图及任务诊断仅保留本地，不随开发仓库共享。测试前提见 [开发指南](development.md)，运行时、共享模型及资源恢复见 [第三方组件配置](third_party_setup.md)；旧机器的结果不能登记为新机器已通过。
