# 数据与当前检查结果

这里保留数据，不是另一组程序入口：

- `sdd_v1/live_sessions/`：原始真人录音，保留原路径、原始样本和 metadata。
- `sdd_v1/duet_inputs/`：双路采集、重放和睁闭眼校准的本地输出，默认由 Git 忽略。
- `sdd_v1/association_validation/`：统一检查最近保存的运行结果。
- 其余保留的 WAV/ZIP：既有声音参考，不是 raw 生理证据。
- `dev/`：本地开发工具输出，已忽略，不作为源代码提交。

旧阶段报告、旧合成控制记录和过期分析文件已删除。技术结论集中在 `docs/TECHNICAL_NOTES.md`；历史版本可通过 Git 查看。
