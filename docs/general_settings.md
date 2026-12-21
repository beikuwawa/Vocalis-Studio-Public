# 设置 → 常规

常规页提供“默认新建项目保存位置”和“界面语言”。默认父目录保存后用于下次打开的新建向导；每个项目仍创建自己的文件夹，不把多个项目内容混放。界面语言提供简体中文、English、日本語，保存后下次启动生效，详见[界面多语言](ui_localization.md)。

## 保存及生效范围

- 沿用唯一的 `<程序目录>/user_data/app_settings.json`，字段为 `general.project_parent`，与个人资料共存。旧文件没有此字段时只在内存补默认，不因读取而重写文件。
- 未设置或字段为空时，使用实际程序旁的 `user_data/projects`，不依赖工作目录，也不回退 AppData 或系统盘。
- 制作项目／工具调用的空战及陆战向导，包括从首页和最近项目所在工作台打开的新建入口，统一通过 `ProjectStore.settings_store` 读取。每次打开新向导读取一次；已打开向导保留原填写内容。
- 向导中手选其他父目录只用于当前新项目，不修改全局默认。用户手动选择优先。
- 仅影响未来新项目。设置保存不会读取旧项目索引以搬家，不迁移文件、不重写旧项目描述或路径，不改变当前项目及运行任务。

配置示意（与原有 `profile` 等字段同在一份 JSON）：

```json
{
  "schema_version": 1,
  "revision": 1,
  "ui_language": "zh_CN",
  "general": {"project_parent": ""},
  "profile": {"name": "", "bio": "", "avatar_file": "", "links": {}}
}
```

## 校验与失败保护

保存在线程池中完成：校验完整路径、按需建立所选父目录、创建并删除一个很小的可写探针，然后复用现有锁、修订检查和原子 JSON 写入。不扫描目录树、不计算文件哈希、不处理已有项目。

不可用磁盘、非目录、不可写目录或配置保存失败均明确提示，保留输入和原有效设置，不回退其他位置。失败后可能留下刚建立的空父目录；不会删除用户目录。坏 JSON 或不支持的版本不会被默认值覆盖。向导读取设置失败时显示原因，用户可修正设置或明确为当次项目手选父目录，不静默替换。

个人主页和常规页各自保存；保存一页不会提交或丢弃另一页的草稿。关闭时有修改可保存、放弃或取消，保存失败留在窗口。

仅修改界面语言时不改默认父目录的原始配置值，不探测项目磁盘，不创建默认项目文件夹；不改已有项目、台词语种或GSV语言参数。

## 开发与验收

- 存储及统一解析：`voicepack_backend/app_settings.py` 的 `AppSettingsStore.default_project_parent(document=None)`、`save_general()`。
- 页面：`voicepack_ui/settings_window.py`；向导：`create_wizard.py`、`tool_creation.py` 共用基础页面；首页将同一设置存储传给 `ProjectStore`。
- 针对性测试：`tests/test_app_settings.py`、`tests/test_general_settings_window.py`、`tests/test_default_project_location.py`。使用隔离配置及测试项目，不需要 GSV、训练或真实个人资料。
