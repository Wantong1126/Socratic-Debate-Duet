# F2 分项验收：独立双路采集

2026-11-18。本轮只完成 guide 的第一个功能：参与者绑定、独立因果处理/时钟/质量状态、持续 raw 记录及同输入重放。没有启动校准、alpha 判定或 EEG→音乐映射，也不改变 F1 声音。

| 当前 stage 的独立验收项 | 需求条目 | 验收方式与状态 |
| --- | --- | --- |
| 双路采集与记录 | IN-01/02（输入部分）、IN-03、RT-02（采集/分析时间部分） | 本轮完成软件验收；双板真人连接待验证 |
| 三轮手动校准与样本检查 | CAL-01/02 | 下一项；按键只标注、记录每段样本范围，拒绝不足/不可分数据 |
| 本人 energy/alpha 基线及 EMG 校准 | IN-01、CAL-02 | 待实现；只使用本人对应有效样本 |
| 预演关联与演出阶段切换 | ST-01/02/03/04 | 待实现；只检查当前功能依赖、禁用预演 blink、清理跨阶段事件 |

## 本机操作

在项目根目录 PowerShell 运行。先启动两块板的 OpenBCI raw/uV 八通道 LSL 输出，确认两块板均为 CH1–CH6 EEG、CH5/6=P3/P4、CH7=vertical EOG、CH8=jaw EMG。列出源身份：

```powershell
python -c "from src.window_engine import list_openbci_lsl,describe_lsl_stream; from dataclasses import asdict; import json; print(json.dumps([asdict(describe_lsl_stream(s)) for s in list_openbci_lsl()],ensure_ascii=False,indent=2))"
```

用上一步的实际 `source_id` 替换下面两个值。目录必须尚不存在，避免覆盖旧记录；省略输出目录会自动创建唯一目录。

```powershell
python -m src.sdd.mapping_audition --performance --acquire-only --mode live --source-id-a "实际A源ID" --source-id-b "实际B源ID" --confirm-live-hardware --duration 60 --acquisition-output reports/sdd_v1/duet_inputs/take01
```

按 Q 或 Ctrl+C 退出。不需要音频设备或 SuperCollider，不启动语音提示。只连接一人时省略另一人的 `--source-id-*`，另一人显示 `disconnected`，不阻止当前人采集。指定了源但找不到它时明确报错，不改绑到另一条流。

终端每秒显示 A/B 的样本数、样本年龄、有效性原因、六通道原始 4–40 Hz 能量和八通道独立质量。默认因果滤波稳定 30 秒、分析窗 2 秒、特征更新 4 Hz；稳定前显示等待。energy 是原始功率，不是已经完成三轮校准的归一化控制。EOG/EMG 在本项保留原始列及质量，未经过 EEG 低通，也未接入事件/速度。

检查 A/B source 身份与板一致；只改变 A 的输入时 B 的能量不跟随；拔掉一路后该路样本变旧，另一路继续；恢复后该路重置滤波并重新等待稳定。不能用这个检查证明两路硬件信号本身没有串扰。重放本次采集：

```powershell
python -m src.sdd.mapping_audition --performance --acquire-only --mode replay --session reports/sdd_v1/duet_inputs/take01 --acquisition-output reports/sdd_v1/duet_inputs/take01_replay
```

`metadata.json` 保存源身份、初始 LSL correction/monotonic offset、处理配置、代码文件哈希；`records.jsonl` 保存带 A/B ID 的全部 raw、原 LSL 时间、映射后的样本时间，以及状态/错误记录。采样率异常与各通道质量分开记录；非有限 raw 值用 JSON null 原位保留，重放还原 NaN。重放使用同一处理器及记录的参与者/时间，输出状态记录，不再复制 raw。当前只支持本分项生成的采集记录；旧单人 raw 仍走原入口。时钟 correction 当前在连接时各取一次，长时间跨机漂移尚未测量；样本年龄不是端到端可听延迟。

## 验证边界

自动化验证命令：

```powershell
python -m unittest tests.test_duet_acquisition tests.test_live_eeg tests.test_performance tests.test_sdd_session tests.test_mapping_audition tests.test_association_check tests.test_audio_protocol
```

固定合成输入覆盖：发现顺序不影响身份、重复/歧义绑定拒绝、冲突单位拒绝、连接失败关闭已开 inlet、两路独立时钟、9 倍功率对照、局部坏通道、断流重置不影响另一人、采样率异常、单人不依赖另一人、缺失样本可记录、现有 CLI 采集→同输入重放结果一致、正常退出关闭 inlet。

本轮上述测试组合共 71 项通过，其中本分项新增 7 项。

当前环境实际发现八通道 LSL 流为 0。真人双流、硬件时间同步、长时间漂移、身体动作准确性与双人现场均未验证。声音代码、score 和参数未变，本轮无需前后音频试听。F1 软件/音频工作已结束，先前扬声器听感边界仍然保留。
