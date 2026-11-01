# 声音程序的开发自检

这两个工具是给改代码的人用的，日常佩戴不需要运行，不需要电极。

| 命令（项目根目录） | 实际做什么 |
| --- | --- |
| `python -m scripts.dev.check_audio` | 静音启动真正的 SuperCollider receiver，发正常/错误/重复消息，检查拒错、眨眼去重、断流淡出，以及退出后原声音节点释放。合并了原 verify_mapping_runtime 和 verify_association_runtime。 |
| `python -m scripts.dev.check_timbre_interaction` | 渲染十段固定声音：五种 colour 各配低/高 brightness，比较稳定后的频谱，确认 colour 是否盖掉 brightness。原名 verify_association_combination。 |

新输出在 `reports/dev/`，整个目录留本地，避免每次自检又给 Git 增加一堆文件；重复运行生成新目录。过去已保存的验证证据保留在 `reports/sdd_v1/association_validation/`。它们不在参与者流程中启动，不代表真人信号、听感或舒适度通过。

检查消息和清理：修改协议、receiver 或节点生命周期后使用第一个。
检查参数互相盖住：修改 brightness/colour 组合后使用第二个。
