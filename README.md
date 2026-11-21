# Socratic Debate Duet（SDD）

F2 可用 `python -m src.sdd.mapping_audition --performance --acquire-only --mode live --stream-name-a "participant_A" --stream-name-b "participant_B" --confirm-live-hardware` 静音检查双路输入并保存 A/B 原始数据。请用两个板实际发布的流名称。单人三轮睁闭眼校准已通过合成测试，待真人验证。命令、重放和验收边界见 [F2 分项验收](docs/F2_ACCEPTANCE.md)。

双人演奏的新需求已整理为 [需求基准](docs/REQUIREMENTS.md) 和 [实现清单](docs/IMPLEMENTATION_PLAN.md)。F1 双声部音乐基础已接入现有入口，当前使用固定控制输入验收。后续会把两路 EEG 及其音乐映射接入演出。下面的单人流程仍可运行。

F1 实时验收：`python -m src.sdd.mapping_audition --performance --mode manual`。离线导出加 `--render-performance`；具体前后对照、试听秒数和验证边界见 [F1 验收说明](docs/F1_ACCEPTANCE.md)。

F4 单人预演重放：现有入口加 `--performance --alpha-association --mode replay --session`，用带标注的本人 raw 建立普通/增强两态。前后对照和试听秒点见 [F4 分项验收](docs/F4_ACCEPTANCE.md)。

F5 的 A drift 可用 `--performance --mode replay` 从已校准的 CH7 录音重算眨眼候选。命令、前后对照和试听秒数见 [F5 实施与验收](docs/IMPLEMENTATION_PLAN.md#f5--a-driftb-tremble-与优先级)。

现在做的是单人进入辩论前的练习：先学会“我的活动怎样改变我的声音”。两人辩论、自我声部辨认与 reimagination 是后续研究，当前没有把它们判为完成。

日常只用一个入口：`python -m src.sdd.mapping_audition`。下一次佩戴前先看 [操作指南](docs/LISTENING_GUIDE.md)；算法、时间、接线和已知限制集中在 [技术记录](docs/TECHNICAL_NOTES.md)。

| 当前关系 | 声音变化 | 当前边界 |
| --- | --- | --- |
| CH5/CH6 的 P3/P4 alpha | 连续明亮度 | 已有真人录音；对比度认可，持续最亮仍刺耳 |
| CH7 垂直 EOG 的眨眼候选 | 一次短暂响度下凹、回弹 | 代码已接通，真人候选可靠性待检验 |
| CH8 咬肌强度 | 连续 sound colour | 放松/轻咬合校准已实现，真人与朗读反馈待验收 |

`all` 按顺序检查三项。没有实现三路同时有效调制；当前 colour 到簧管/玻璃端会盖掉 brightness。

从项目根目录运行最短的试听：

```powershell
python -m src.sdd.mapping_audition --mode manual --association-check all --check-output reports/sdd_v1/association_checks/manual_all
```

每项 24 秒。真人采集、无声检查和同份 raw 重放命令见操作指南。`--alpha-check-output` 命令保留。默认声音继续使用已认可的 brightness contrast 配置。

当前目录只需认这些：

| 位置 | 放什么 |
| --- | --- |
| `src/sdd/` | 当前流程、特征、raw 记录/重放和音乐映射 |
| `src/eeg_control_session.py`、`src/eeg_preprocessing.py` | 共享因果 EEG 处理，不再藏在 demo 文件里 |
| `src/sonification/`、`sound/` | 协议、持续声部、receiver 和既有音色资源 |
| `config/` | 处理规则、声音参数和已填事实的接线记录 |
| `tests/` | 自动检查；不是参与者需要做的动作 |
| `scripts/dev/` | 两个开发工具：检查声音接收/退出；检查音色是否盖掉明亮度 |
| `reports/sdd_v1/live_sessions/` | 真人 raw，保留原路径和数据 |
| `reports/sdd_v1/association_validation/` | 最近一次统一检查的验证证据 |
| `recordings/` | 保留的声音参考，属于数据，不是程序入口 |

旧 demo、Tidal/audification 原型、归档文档、过期计划、无关测试与合成演示记录已删除。当前依赖的声音资源保留。真人 raw 和声音参考未删除；需要历史代码时使用 Git 历史，不在工作目录保留副本。
