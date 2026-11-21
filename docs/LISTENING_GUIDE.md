# 日常操作 — 单人声音关联练习

双人开发当前进入 F2 的静音采集与三轮睁闭眼检查：同一入口加 `--performance --acquire-only --mode live`，显式指定 A/B 各自的流名称（`--stream-name-a/b`）或唯一 source_id；加 `--calibrate-participant A` 或 `B` 可检查一人。[完整命令与验收](F2_ACCEPTANCE.md)。本项不播放声音，校准待真人验证，未接入演出。以下为原有单人操作。

只用 `python -m src.sdd.mapping_audition` 这一个入口。从 `D:\sdd-sonification` 运行；每次开始和结束都会打印实际目录。目录已存在时生成 retry 新目录。

## 1. 先听声音，不用戴电极

```powershell
python -m src.sdd.mapping_audition --mode manual --association-check alpha --check-output reports/sdd_v1/association_checks/manual_alpha
```

24 秒明亮度低→中→高→低。眨眼检查将 alpha 换为 blink。咬肌速度见文末独立命令；旧 all 入口已停用。

## 2. 佩戴后自动提示、自动录制

已有布局：CH5=P3、CH6=P4、CH7=垂直 EOG、CH8=咬肌 EMG；SRB2 耳夹参考，BIAS。CH1–CH4 本轮可关闭或为零。接线记录已经按项目事实填入 `config/association_montage.local.json`；只需核对本次实际启用状态与文件列明的少数未记录细节，再将 `confirmed` 改为 true。不要重新填写整份空模板。

```powershell
python -m src.sdd.mapping_audition --mode live --association-check alpha --stream-name obci_eeg1 --confirm-live-hardware --montage config/association_montage.local.json --check-output reports/sdd_v1/live_sessions/association_alpha
```

使用实际 LSL 名称。按提示完成校准、正式验证和朗读，约 7–8 分钟加启动/等待时间。无需数字键或 V；Q 停止。中途切换、暂停、重置或持续断流会终止为 INCOMPLETE，已有数据仍保存。

blink 和 jaw 只显示终端文字，不播语音。

## 3. 先无声检查，再从同一份 raw 重放

将下面的 `--session` 换成上一步实际打印的目录，包括可能的 retry 后缀。

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check alpha --inspect --session reports/sdd_v1/live_sessions/association_alpha --check-output reports/sdd_v1/association_checks/inspect_alpha

python -m src.sdd.mapping_audition --mode replay --association-check alpha --session reports/sdd_v1/live_sessions/association_alpha --check-output reports/sdd_v1/association_checks/replay_alpha
```

重放会从原始样本重新滤波和校准，自动选择有效阶段并在录音末尾停止。不用猜 start/duration。它打印录制时和当前的代码/声音版本；无法使用的通道明确跳过。

也可以用 `--start 21 --duration 7` 只听 raw 时间轴的 21–28 秒；截取前仍用完整 raw 重算校准。终端每秒显示 `PLAYHEAD raw=...s`，眨眼响度事件显示 `BLINK raw=...s`。时间零点是第一条原始样本，不是命令启动或重放启动时刻。记录保存的是 raw 和控制事件，重放是用合成器重新生成声音，没有混入原来的语音播报；它不是现场音频文件。`INCOMPLETE` 的有效片段也能重放。

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check blink --session reports/sdd_v1/live_sessions/blink_live_retry01 --start 21 --duration 7 --check-output reports/sdd_v1/association_checks/replay_blink_excerpt
```

上述 alpha 命令可换为 blink；jaw 的参数见文末。旧 alpha 录音只适合 alpha：

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check alpha --session reports/sdd_v1/live_sessions/alpha_open_closed_20261011_04_retry01 --check-output reports/sdd_v1/association_checks/replay_old_alpha
```

## 看什么结果

输出目录的 `association_check_summary.json` 记录各项 COMPLETE / INCOMPLETE / UNAVAILABLE、数据覆盖与缺失、无效原因、校准范围、控制贴顶比例、实际音乐参数和眨眼候选时间。提示次数不是动作次数；没有真人动作标注，就没有“检测准确率”。

raw、特征、提示和实际控制在同一份记录里可对时。语音起播未实测，记 unknown。COMPLETE 只说明流程走完，不说明关联、听感或舒适度通过。

默认 brightness 参数与 alpha 算法保留。作者认可对比度，但持续最亮约 20 秒仍刺耳。完整三路组合尚未完成。

详细接线、算法、时间和开发工具解释见 [技术记录](TECHNICAL_NOTES.md)。

现有五候选手动菜单与 `--alpha-check-output` 保持兼容。旧 demo 和归档说明已删除，日常只使用本文的统一入口。

## 咬肌 speed

同一 performance 引擎支持 A 选弦、B 逐音及 B 固定五秒选组。以下检查使用固定等概率 EEG；CH8 只改速度。`--parts A` / `B` 可隔离角色。

```powershell
python -m src.sdd.mapping_audition --performance --association-check jaw --mode manual --parts duet --render-performance
python -m src.sdd.mapping_audition --performance --association-check jaw --mode live --parts A --stream-name-a participant_A --confirm-live-hardware
python -m src.sdd.mapping_audition --performance --association-check jaw --mode replay --parts B --session D:/sdd-sonification/reports/sdd_v1/live_sessions/jaw_live --render-performance --performance-output reports/sdd_v1/f3_selection/jaw_recording
```

实时检查按文字依次等待滤波、放松、三轮轻咬/放松，校准达到门槛后发声；Q 退出。双路检查用 `--parts duet --stream-name-a participant_A --stream-name-b participant_B`；双方独立校准和速度。记录保存在输出目录的唯一 raw 子目录，含身份、校准标记和原始八列。当前 raw 重算入口只支持原单人 A 记录，双路新记录尚未接入该重算入口。

手动输入为 0–8 秒放松、8–16 秒活动、16–24 秒放松。导出的 before.wav 是同样输入但将 J 固定为 0 的对照；after.wav 应用 J。保持音量一致，听 9–15 秒 B 的密度增加、A 的选弦机会增多，17–23 秒逐渐放缓。两版增益、音色、包络、混响相同；重叠发音增加会自然提高混音能量，没有咬肌→振幅控制。真实 jaw_live 的原始记录状态为 INCOMPLETE，只使用已成功校准的有效片段，不能据此声称整场真人通过。

验证：102 项测试通过；手动与真实 raw 对照为 48 kHz 双声道、无削波、尾部静音。合成八列输入通过真实音频服务器的实时校准、发声及清理；真人佩戴延迟和主观听感待验。旧 reports 下临时试听脚本已删除，复用现有模块与唯一 CLI。
