# Effect Estimates 提交说明

## 好任务
催化性能评估常涉及双臂对比、多组催化体系方差分析、配对前后变化、相关趋势与多元回归，容易因未预声明分析计划、把编码整数当连续变量或遗漏多重比较校正导致结论失真。本技能把统计设计与数据复核绑定为单一可重放证据链。

## 好作品
- 核心入口 [estimate.py](scripts/estimate.py) 与独立重算脚本 [recheck.py](scripts/recheck.py) 覆盖 Welch/Student t、Mann-Whitney、ANOVA/Welch ANOVA/Kruskal（附 Holm 两两比较）、配对 t/Wilcoxon、Pearson/Spearman、Fisher/卡方与 HC3 OLS。
- 内置 [source_tools.py](scripts/source_tools.py) 支持只读 SQLite 快照、镜像表一致性对账、显式 `column_roles` 检查及衍生列空值安全求值。
- 配合 [workflow.py](scripts/workflow.py) 提供只读 `--inspect`、三形态 `output_contract` 解析、产物别名自动映射及 `--finalize-values` 原子签收。

## 好效果
- 全量 `37/37` 洁净室单元测试与 `6/6` 对抗探针通过，覆盖假设诊断、Cook 删点重拟合、缺失码不插补与重复记录敏感性分析。
- 端到端实测产出 `interpretation.md`、`analysis_evidence.json`、`assumptions.json`、矢量图件及可离线重放脚本 `reproduce.py`。
