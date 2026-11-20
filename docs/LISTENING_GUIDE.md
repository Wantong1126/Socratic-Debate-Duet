# 日常操作 — 单人声音关联练习

双人开发当前进入 F2 的静音采集与三轮睁闭眼检查：同一入口加 `--performance --acquire-only --mode live`，显式指定 A/B 各自的流名称（`--stream-name-a/b`）或唯一 source_id；加 `--calibrate-participant A` 或 `B` 可检查一人。[完整命令与验收](F2_ACCEPTANCE.md)。本项不播放声音，校准待真人验证，未接入演出。以下为原有单人操作。

只用 `python -m src.sdd.mapping_audition` 这一个入口。从 `D:\sdd-sonification` 运行；每次开始和结束都会打印实际目录。目录已存在时生成 retry 新目录。

## 1. 先听声音，不用戴电极

```powershell
python -m src.sdd.mapping_audition --mode manual --association-check all --check-output reports/sdd_v1/association_checks/manual_all
```

每项 24 秒：明亮度低→中→高→低，手动响度短包络，声音色彩低→中→高→低。它不生成真人 raw，也不证明生理关联。先确认声音变化能听出、听着舒适。

## 2. 佩戴后自动提示、自动录制

已有布局：CH5=P3、CH6=P4、CH7=垂直 EOG、CH8=咬肌 EMG；SRB2 耳夹参考，BIAS。CH1–CH4 本轮可关闭或为零。接线记录已经按项目事实填入 `config/association_montage.local.json`；只需核对本次实际启用状态与文件列明的少数未记录细节，再将 `confirmed` 改为 true。不要重新填写整份空模板。

```powershell
python -m src.sdd.mapping_audition --mode live --association-check all --stream-name obci_eeg1 --confirm-live-hardware --montage config/association_montage.local.json --check-output reports/sdd_v1/live_sessions/association_all
```

使用实际 LSL 名称。按提示完成校准、正式验证和朗读，约 7–8 分钟加启动/等待时间。无需数字键或 V；Q 停止。中途切换、暂停、重置或持续断流会终止为 INCOMPLETE，已有数据仍保存。

blink 和 jaw 在真人、手动及重放模式都只显示终端文字，不播语音；all 从 alpha 切到 blink/jaw 时会取消尚未播完的 alpha 提示。

## 3. 先无声检查，再从同一份 raw 重放

将下面的 `--session` 换成上一步实际打印的目录，包括可能的 retry 后缀。

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check all --inspect --session reports/sdd_v1/live_sessions/association_all --check-output reports/sdd_v1/association_checks/inspect_all

python -m src.sdd.mapping_audition --mode replay --association-check all --session reports/sdd_v1/live_sessions/association_all --check-output reports/sdd_v1/association_checks/replay_all
```

重放会从原始样本重新滤波和校准，自动选择有效阶段并在录音末尾停止。不用猜 start/duration。它打印录制时和当前的代码/声音版本；无法使用的通道明确跳过。

也可以用 `--start 21 --duration 7` 只听 raw 时间轴的 21–28 秒；截取前仍用完整 raw 重算校准。终端每秒显示 `PLAYHEAD raw=...s`，眨眼响度事件显示 `BLINK raw=...s`。时间零点是第一条原始样本，不是命令启动或重放启动时刻。记录保存的是 raw 和控制事件，重放是用合成器重新生成声音，没有混入原来的语音播报；它不是现场音频文件。`INCOMPLETE` 的有效片段也能重放。

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check blink --session reports/sdd_v1/live_sessions/blink_live_retry01 --start 21 --duration 7 --check-output reports/sdd_v1/association_checks/replay_blink_excerpt
```

所有命令把 `all` 换成 `alpha`、`blink` 或 `jaw` 即可单独做一项。旧 alpha 录音只适合 alpha：

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check alpha --session reports/sdd_v1/live_sessions/alpha_open_closed_20261011_04_retry01 --check-output reports/sdd_v1/association_checks/replay_old_alpha
```

## 看什么结果

输出目录的 `association_check_summary.json` 记录各项 COMPLETE / INCOMPLETE / UNAVAILABLE、数据覆盖与缺失、无效原因、校准范围、控制贴顶比例、实际音乐参数和眨眼候选时间。提示次数不是动作次数；没有真人动作标注，就没有“检测准确率”。

raw、特征、提示和实际控制在同一份记录里可对时。语音起播未实测，记 unknown。COMPLETE 只说明流程走完，不说明关联、听感或舒适度通过。

默认 brightness 参数与 alpha 算法保留。作者认可对比度，但持续最亮约 20 秒仍刺耳。三项目前依次检查；colour≥1 会盖掉 brightness，尚未完成三路组合。

详细接线、算法、时间和开发工具解释见 [技术记录](TECHNICAL_NOTES.md)。

现有五候选手动菜单与 `--alpha-check-output` 保持兼容。旧 demo 和归档说明已删除，日常只使用本文的统一入口。
