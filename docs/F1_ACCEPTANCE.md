# F1 双声部音乐基础验收

2026-11-16。本项已实现，软件与音频渲染验证通过，扬声器听感待作者验收。输入为固定音乐控制，不是真人 EEG，也没有伪造校准或 alpha 检测。

| 可独立验收功能 | 对应需求 | 验收方式 |
| --- | --- | --- |
| 独立音乐状态、A 六通道浮动和弦与 B 五声音阶音组 | IN-01（音乐状态部分）、MUS-01 | 状态/目标隔离测试；按通道强制抽选核对完整音高与四至六音掩码；现场/诊断配置一致；分别听 A/B/合奏 |
| A 持续和弦与普通换弦 | MUS-02/03 | 换弦只写另一 bank，不创建节点或重启 life；试听 3–6 秒 |
| B 较高音区、柔和逐音 | MUS-02/03 | 独立时钟与短包络；试听 9–15 秒，频谱检查最高 1174.66 Hz 未截成 500 Hz |
| 固定明暗端点、频谱与增益分离 | AL-03/04、SEL-02（无 jaw 音色/增益映射） | 同一和弦下只更新泛音权重；试听 17–23 秒；频谱测量 |

## 命令与声音

在项目根目录 PowerShell 运行，实时播放与离线渲染使用同一个 `PerformanceEngine`、score、SynthDef 工厂及 preset。现有单人模式保持兼容。

```powershell
python -m src.sdd.mapping_audition --performance --mode manual
python -m src.sdd.mapping_audition --performance --mode manual --render-performance
```

输出为 `reports/sdd_v1/f1_acceptance/after.wav`，24 秒音乐加 4 秒收尾。`--parts A` / `--parts B` 可隔离声部，建议配合 `--performance-output` 保存到不同子目录。默认 0–8 秒 A，8–16 秒 B，16–24 秒合奏；切换时有短淡入淡出。

本轮已保存修改前核心并完成完全相同 score 的前后渲染：

```powershell
python -m src.sdd.mapping_audition --performance --mode manual --render-performance --compare-core reports/sdd_v1/f1_acceptance/core_before.scd
Start-Process reports/sdd_v1/f1_acceptance/before.wav
# 听完 before 后再运行下一行；保持系统音量不变。
Start-Process reports/sdd_v1/f1_acceptance/after.wav
```

若要在新的 checkout 重建本轮前版本（只创建不存在的快照，避免覆盖）：

```powershell
New-Item -ItemType Directory -Force reports/sdd_v1/f1_acceptance | Out-Null
if (!(Test-Path reports/sdd_v1/f1_acceptance/core_before.scd)) {
    python -c "import pathlib,subprocess; p=pathlib.Path('reports/sdd_v1/f1_acceptance/core_before.scd'); p.write_bytes(subprocess.check_output(['git','show','HEAD:sound/eeg_harmonic_field_v2_core.scd']))"
}
```

以上 `HEAD` 命令仅适用于本轮改动尚未提交时；提交后应使用本轮改动前的 commit。生成数据被 gitignore 排除。

原版没有双声部入口；`before.wav` 是同一套新双声部控制 score 通过修改前合成核心的结果，不声称原版已实现双人演奏。两版固定音组、音序、速度、明暗切换、增益、混响及输出音量；旧核心不认识 B 的逐音包络，因此差异正是本轮新增的合成行为。随机振荡器起始相位/混响状态不用于逐样本抵消比较。

| 具体听哪几秒 | 判断什么 |
| --- | --- |
| 3–6 秒 | A 在 4.04 秒普通换弦，持续声流衔接，没有重新慢起音或空洞 |
| 9–12 秒 | B 的 G5→A4→C5→E5 逐音能否分辨；改后应有柔和起落，避免持续音高切换感 |
| 13–15.2 秒 | B 的 A5、D6 高音是否保持音高且不过分刺耳；特别是 14.44 秒的 D6 |
| 16.5–17.7、19.2–20.2、22.4–23.4 秒 | 正常→亮→正常；A 和弦保持不变，亮态应是泛音增加；合奏中能否辨认低部 A 与高部 B |

## 实际验证

- `test_performance.py` 4 项：独立状态/路由、逐音顺序与下一音换组、A 换弦不重启且 B 继续、停顿不补播、高音配置与确定性。
- 现有 `test_mapping_audition.py` 23 项、`test_audio_protocol.py` 9 项回归通过。
- before/after 的 score SHA-256 相同。两版均成功渲染 48 kHz 双声道，有限数值、无削波、末尾静音。峰值分别 0.0461 / 0.0413；整体 RMS 分别 −41.25 / −43.88 dBFS。未做逐文件响度归一化；包络变化会改变 RMS，能量归一化不等于主观响度相同。
- A/B 单独渲染通过。A 固定和弦的谱重心：正常 384.6 Hz →亮 885.0 Hz →正常 385.1 Hz；2 kHz 以上功率占比约 0.0066%→6.47%→0.0093%。这是频谱结果，不是 centroid 目标控制器。
- 实时入口使用本机 WASAPI 输出完成同一段 score，服务器正常退出，未遗留 sclang/scsynth 进程；已验证播放链路，未以启动日志代替实际听感。
- B 实际 WAV 在 13.64 / 14.44 秒后测得主峰约 880 / 1175 Hz。高音逐泛音在 0.40–0.45 倍采样率间渐隐，超过上限的部分不进入混音；旧 wavetable 路径保留给旧录音。

真人双流接入、双人扬声器辨识、主观柔和度与明暗反差均未标为通过。下一项为 F2 双人采集、三轮手动推进校准与阶段管理；本轮没有实施 F2–F6 的映射和事件。


## 2026-11-16 ?????????

A/B ??????????????A ???? 2 ???????? 1.35 ???? 5.5 ??B ?? 60 ms ??????? 110 ms ????? 2.6 ??B ??????????? bank ??????? 40 ms ?????????????? attack ?????B ????????? 5 ???????????? 180 ms??? tremble ?????????????????

??????????? 3.5 kHz ?????????? Nyquist ??????? LFO??????????????????????????????????????????? F1?????????

?????? `reports/sdd_v1/f1_acceptance/approved_pad/`?`before_matched.wav` / `after_matched.wav` ??????? RMS ?????????????????`fast/after.wav` ? B ? 0.2 ?????????????????????





2026-11-17: The author selected winter/after.wav, withdrew the later source experiments, and requested four basic controls from the reference image. See [current timbre settings](WINTER_TIMBRE.md). This supersedes the later source-comparison and indefinite-hold revisions. The current source uses six additive partials; no saw/detune candidate remains.
