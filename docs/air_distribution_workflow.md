# 空战正式成品分配

在“项目制作 → 空战 → 校对打包”选择“预览空战分配”。预览按当前制作语种的 65 个稳定触发键及文件名，读取该语种实际配置的正式成品目录。中文、日语和英语使用同一套角色规则。缺项或无效文件列在预览中，须补齐后才能应用。

确认操作绑定预览时的项目、制作语种、来源和目标目录。复制由现有 AudioExportCoordinator 调度，沿用进度、取消和发布锁。旧版“更多 → 分配中文正式成品”入口仍使用其原有的正式导出登记校验。

## 已确认规则版本1

规则ID：`VocalisStudio.AirDistribution`；实现：`voicepack_backend/air_distribution_rules.py`。完整规则及其SHA随每次分配保存，匹配精确stem，保留实际扩展名，不做模糊匹配。

| 集合 | 数量 | 规则 |
|---|---:|---|
| all | 65 | 全部正式成品原样保留，不移动或删除 |
| betty | 62 | all排除`radar_lock`、`missile_launch`、`vws_low_consumables` |
| rita | 59 | betty再排除`vws_warning`、`vws_out`、`vws_caution`、`vws_chaff_flare_low`、`vws_dangerous_vibration`；新增下列两份副本并保留原名 |
| xiao906 | 43 | all排除两个无前缀项及下列21项；新增`vws_critical_angle_2`副本，原名保留；`vws_low_consumables`只留一份 |

rita副本：

- `vws_critical_engine_vibration` → `vws_critical_engine_vibration (2)`（括号前一个空格）。
- `vws_jammer` → `vws_jammer_v2`。

xiao906额外排除：

```text
vws_tailrotor_gearbox_failure
vws_roll_right
vws_roll_left
vws_right_generator_failure
vws_main_gearbox_failure
vws_out
vws_missile
vws_left_generator_failure
vws_increase_engine_rpm
vws_hydrosystem_failure
vws_decrease_right_engine_rpm
vws_decrease_left_engine_rpm
vws_decrease_engine_rpm
vws_critical_right_engine_vibration
vws_critical_left_engine_vibration
vws_critical_engine_vibration
vws_counter
vws_check_mech
vws_chaff_flare_low
vws_chaff_flare
vws_caution
```

所有三个目标均保留`vws_missile_launch`；它与无前缀`missile_launch`是两个独立触发。排除只指本次目标集合。

## 发布与恢复

当前语言根内先建立唯一`.vocalis-distribution-ID`暂存，复制并独立读取每个副本验证SHA／规格，核对完整集合和数量。核对后项目或源文件变化，旧请求拒绝发布；待确认签名绑定来源修订，不随着UI编辑改变。

现存目标目录完整保留至`.distribution-backups/ID/<目标>`，包括额外用户文件，再发布本次精确集合；不永久删除额外文件。all原音频不移动。只有三个目录均验证通过、结果记录成功才算分配完成。取消或普通异常仍持有原发布锁，补偿恢复旧目标；未完成副本和诊断留在暂存，不冒充正式成品。三个目录的发布不是单一原子事务，异常日志包含各目录状态；真实断电后的自动恢复尚未验收，需按日志和完整备份核对，勿直接删除备份。

权威分配记录为布局2的`项目内部/导出与分配记录/audio_distributions.json`，保存规则身份、来源SHA／修订、复制集合和备份位置；项目内地址用相对路径。历史`all`索引、模型、原生成音频、处理基底和剪辑记录不修改。目录重新分配不改变已确认的声音效果。

## 本轮验证边界

精确规则和安全复制使用65项有信号PCM16测试夹具隔离验证；来源登记／修订匹配检查是明确标注的测试替身。文件复制、完整解码、SHA、数量、符号链接、备份、取消和失败回退使用实际文件系统。真实用户项目另行只读核验，若其65项未齐全，不能将夹具结果写成用户三目录已完成。

本轮实际迁移及逐项清单位于`verification/air_distribution_20261014/`。实际迁移源以真实最近项目定位，原项目保留；制作仍逐条生成，新生成一次声音处理，入轨后剪辑／试听／导出不重复DSP。
