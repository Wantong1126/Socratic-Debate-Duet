# 声音程序的开发自检

这些工具是给改代码的人用的，日常佩戴不需要运行，不需要电极。

| 命令（项目根目录） | 实际做什么 |
| --- | --- |
| `python -m scripts.dev.check_audio` | 静音启动真正的 SuperCollider receiver，发正常/错误/重复消息，检查拒错、眨眼去重、断流淡出，以及退出后原声音节点释放。合并了原 verify_mapping_runtime 和 verify_association_runtime。 |
| `python -m scripts.dev.check_timbre_interaction` | 渲染十段固定声音：五种 colour 各配低/高 brightness，比较稳定后的频谱，确认 colour 是否盖掉 brightness。原名 verify_association_combination。 |
| `python -m scripts.dev.check_harmonic_ground --capture-original --output reports/dev/ground_take`，修改后在同一目录运行 `--finish` | 修改前保存正式 A 路源码、配置、选弦记录，渲染原版和只去回声版；修改后渲染 1.3 秒换弦、两段干声与 drift。直接读取同一 SynthDef 的起音/包络，核验重复选择、提前释放和五步返回。仅 MP3 副本用固定增益匹配整体响度；原始 WAV 保留工程增益和 limiter。需另装 `imageio-ffmpeg`。已有 2026-12-06 快照可直接 `--finish` 重渲染。 |
| `python -m scripts.dev.check_harmonic_cleanup` | 使用本轮已保存的改前源码/配置，与当前现场 A 路渲染同一段 b=0.5 和弦；固定增益匹配两份 MP3 的响度。另检验六音 b=1 加 drift 时的合成和混响电平、limiter 前峰值，以及 1.3 秒普通衔接和 2.2 秒停止释放。若需先保存另一份改前快照，用 `--capture-before --output reports/dev/cleanup_take`，修改后去掉 `--capture-before` 运行同一输出目录。 |

新输出在 `reports/dev/`，整个目录留本地，避免每次自检又给 Git 增加一堆文件；前两个工具重复运行生成新目录，harmonic ground 则在指定目录保留修改前的快照。过去已保存的验证证据保留在 `reports/sdd_v1/association_validation/`。它们不在参与者流程中启动，不代表真人信号、听感或舒适度通过。

检查消息和清理：修改协议、receiver 或节点生命周期后使用第一个。
检查参数互相盖住：修改 brightness/colour 组合后使用第二个。
