---
name: cell-ledger
description: 面向催化与材料实验数据的宽表、长表、汇总表及多文件同构表清洗；保留真零与检出限方向，采用精确有理数单位换算、确定性同键裁决与全坐标原表独立复算。
---

# Cell Ledger｜催化实验数据表清洗与全链路核验

通读 `/input/case.json`、`/input/task.md`、字段字典与计量口径后再执行清洗。保持 `/input` 只读、方案放 `/app/work`、核验产物落盘 `/app/output`。全部脚本均支持 `-i/--input`、`-w/--work`、`-o/--output`。单案预算 64 轮 / 900 秒，末段预留 180 秒做原表复算与契约核对。

## 第 1 步：只读盘点真实源表

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/normalize.py" --inspect
```

- 只读盘点在空目录同样返回 `0`，自动识别 `UTF-8` / `UTF-16` / `GB18030` 编码、分隔符、真实列名、SQLite 只读表及宽表/长表/汇总结构，并在 `/app/work` 输出 `recipe_digest.md` 与 `recipe.starter.json`。
- 样品号、批次号、薄膜编号与催化剂代号一律按文本保存，保留前导零；绝不从汇总均值或计数反推原始个体重复。

## 第 2 步：按真实口径编写 `/app/work/recipe.json`

严禁直接交未核对的 starter。按 `/input/task.md` 与原表字段写入方案（自动兼容 `file`/`source`、`keys`、`duplicate_strategy`、`measurements` 等常见别名并忽略 `notes` 等说明字段）：

```json
{
  "table": "assay.csv",
  "identity": ["batch", "film"],
  "missing_codes": ["NA", -999],
  "allow_zero_as_missing": false,
  "dedup": "exact",
  "measures": {
    "heat": {"from": "mW", "to": "W", "places": 8, "lod": "0.01", "uloq": "400"},
    "temperature": {"from": "K", "to": "C", "places": 2, "range": [0, 120]}
  }
}
```

- **长表格式**：改写 `"analyte"`、`"value"`、可选 `"unit_column"` 及分指标目标单位 `"to": {"heat": "W", "yield": "%"}`（自动拦截跨量纲换算）。
- **已汇总统计表**：声明 `"grain": "summary"`（或沿用盘点识别的汇总结构），按原粒度输出 `summary.csv`，不虚构个体行。
- **多文件同构表**：用 `"sources": [{"file": "run1.csv"}, {"file": "run2.csv"}]` 合并表头一致的多批次文件（可按项指定 `encoding`、`delimiter` 或 SQLite `relation`）。

## 第 3 步：标准化清洗与原表独立复算

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/normalize.py"
python3 -B "$BASE/scripts/reconcile.py"
```

### 数值保真、截尾与同键裁决规范
- **文本与复杂读数**：在 `repairs.csv` 如实记录 BOM、不可见字符、全角字符与科学计数法（`1.20×10⁻³`）；原生解析 `中心值 ± 离散量`（拒绝负离散量）及 `[a, b]`/`(a, b]` 区间（拒绝倒置端点）。
- **精确有理数换算**：严格区分 `mW` 与 `MW`、`m²` 与 `m⁻²`，保留有效末位零；温标平移仅作用于中心值与区间端点，`±` 后的离散量只乘比例系数。
- **真零与检出限隔离**：清晰区分 `measured`、`zero`、`missing`、`censored`、`invalid` 五类状态；除非字典明确授权 `allow_zero_as_missing: true`，实测 `0` 绝不误判为缺失；`<LOD` / `<LOQ` / `>ULOQ` / `ND` 单独写入 `*_bound` 与 `*_operator`，严禁拿半检出限冒充点估计。
- **四种同键策略**：`exact`（未舍入前等价才合并，实质冲突整组入 `conflicts.csv`）、`most_complete`（按完整度与稳定文本序择优）、`{"policy": "authority", "column": "origin", "order": ["signed", "draft"]}`（权威排序优先）、`hold`（全部重复键隔离）。同步产出 `row_lineage.csv`、`ledger.csv` 与分项台账 `missing.csv`、`duplicates.csv`、`outliers.csv`（Tukey `1.5×IQR` 与 `|Modified-Z| > 3.5` 仅标记不删值）。

## 第 4 步：三模式契约自动对齐与终验

无需手写 `bind`，脚本自动把 JSON Schema、嵌套对象与平铺三类 `output_contract` 中的常见交付键（`cleaned_csv`、`clean_csv`、`summary_csv`、`report_md`、`summary_json`、`row_lineage_csv`、`ledger_csv`、`cell_audit_csv`、`duplicates_csv`、`conflicts_csv`、`missing_csv`、`outliers_csv` 等）绑定到对应产物并遵循定制文件名。`allowed_files` 为空或缺失时公开完整证据包；非空白名单时其余审计文件保留在 `/app/work/evidence`。

歧义日期、软范围提示与离群标记仅写入 `warnings[]`，有效运行保持 `status: "completed"`、`contract_valid: true`、`all_present: true`（退出码 `0`）。仅当 `output_contract_check.needs_agent_mapping` 列有额外计算字段时，将核定键值写入 `/app/work/contract_values.json` 后执行终验叠加：

```sh
python3 -B "$BASE/scripts/normalize.py" --finalize-values /app/work/contract_values.json
python3 -B "$BASE/scripts/reconcile.py"
```

可用交付目录中的 `reproduce.py` 配合原输入在独立目录重放核对。详见 [领域换算细则](guides/domain.md) 与 [契约复核说明](guides/contract.md)。
