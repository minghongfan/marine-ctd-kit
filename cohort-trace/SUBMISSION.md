# Cohort Trace 提交说明

## 好任务
多源催化实验往往分散在多张 CSV/TSV 表与只读 SQLite 数据库中，需要按严格主键拼接队列、过滤仪器质控异常、区分技术重复与独立反应器，并在同一证据链下完成描述统计、组间比较、相关性、列联表和 OLS 回归分析。本技能解决静默多对多膨胀、缺失码误当实测零以及图数口径不一致等科研隐患。

## 好作品
- 管线由 [publish.py](scripts/publish.py)、[roster.py](scripts/roster.py)、[inference.py](scripts/inference.py)、[quality.py](scripts/quality.py) 与独立复核器 [confirm.py](scripts/confirm.py) 构成，严格冻结五阶段检查点并拒绝 WAL 未合并数据库与越权 SQL。
- 自动记录 `raw_snapshot.csv`、`cleaned.csv`、`row_quality.csv`、`exclusions.csv` 与 `members.csv`，以 1.5 IQR 与修正 Z 仅标记不删点，并保留 HC3 稳健标准误、Cook 距离敏感性与 Holm 校正。
- 通过 [workflow.py](scripts/workflow.py) 支持只读 `--inspect`、JSON Schema / 嵌套描述符 / 自定义文件名别名（如 `summary.json`、`cleaned_data.csv`）及 `--finalize-values` 原子覆盖。

## 好效果
- 洁净室 `48/48` 单元测试与 `6/6` 故障探针全部通过，覆盖复合主键前导零保护、镜像表校验、检查点防篡改及图点反查。
- 端到端实测通过多表联结、缺失自定义字段 `partial` 提示与 `--finalize-values` 收口至 `status=completed` 与 `contract_valid=true`。
