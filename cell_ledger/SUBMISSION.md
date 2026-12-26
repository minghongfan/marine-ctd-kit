# Cell Ledger｜催化实验数据表清洗与全链路复算

## 好任务

催化筛选与反应动力学记录表常混杂多种数据组织方式（宽表、长表、汇总统计表及多批次拆分文件），并伴随前导零编号、跨编码文本（UTF-8 / UTF-16 / GB18030）、不可见字符、科学计数法、`±` 离散量、区间值、检出限截尾（`<LOD`/`<LOQ`/`>ULOQ`/`ND`）及同键重复冲突。常规表格脚本若缺失真零保护、跨量纲防护或单元格坐标溯源，极易在清洗阶段引入难以察觉的数值污染。

- **适用范围**：针对 CSV、TSV 或只读 SQLite 快照中的宽表、长表、汇总表与多文件同构表，完成可审计清洗、精确单位换算、同键裁决与全坐标有理数复算，交付符合 `output_contract` 的产物与 `result.json`。
- **明确边界**：不猜测未在文档中声明的计量单位，不以半检出限替换截尾读数，不自动剔除离群点，也不从已汇总统计表凭空生成个体观测记录。

## 好作品

本 Skill 采用「只读真实画像 → 核定清洗方案 → 标准化构建 + 独立原表复算」的确定性架构：

- **文档与规范分工**：[SKILL.md](SKILL.md) 明确两步核心命令（`--inspect` → `normalize.py` + `reconcile.py`）、四类表型配置、数值保真规则与合同签收；[guides/domain.md](guides/domain.md) 与 [guides/contract.md](guides/contract.md) 说明单位/截尾细则与契约校验规范。
- **核心脚本与防呆机制**：
  - `scripts/intake.py` & `scripts/normalize.py`：只读盘点真实源表（识别编码、分隔符、列名、SQLite 表与宽/长/汇总结构，空目录返回 `0`）；兼容宽表、长表（`analyte`/`value`/`unit_column`/`to` 分指标换算并拦截跨量纲）、汇总表（保留原粒度产出 `summary.csv`）及多文件 `sources[]`；用 `Decimal`/有理数执行单位换算（严格区分 `mW`/`MW`、`m²`/`m⁻²`，温标平移不误移 `±` 离散量），保护真零、校验区间合法性，并提供 4 种确定性去重策略及独立质量台账。
  - `scripts/reconcile.py` / `scripts/workflow.py` / `scripts/guard.py` / `scripts/release.py`：从只读原件独立重算坐标与逆单位换算；支持 JSON Schema、嵌套对象与平铺三类 `output_contract` 及无 `bind` 自动交付键别名绑定与定制文件名；软告警写入 `warnings[]` 不误降级有效交付；支持幂等覆写、独立 `--finalize-values` 叠加与 `reproduce.py` 重放。

## 好效果

以下均为本机离线合成夹具实跑结果（`PYTHONDONTWRITEBYTECODE=1`），不代表或宣称官方隐藏案例分数：

- **全量单元测试**：`python3 -B -m unittest discover -s tests -v` **43/43 全部通过（0 失败，0 错误，0 跳过）**，完整覆盖宽表、长表、汇总表、多文件同构表、`±` 离散量与区间值、UTF-16/GB18030 解码、真零保护、4 种去重裁决、方案字段别名、无 `bind` 三模式合同自动映射、篡改拦截与 `reproduce.py` 独立重放。
- **离线对抗探针**：`python3 -B verify/spec_probes.py` **6/6 全部通过**（覆盖真零误设哨兵拦截、跨量纲单位拦截、亚精度冲突检出、歧义日期保留告警、虚构截尾值拦截与主键互换检出）。
- **已知限制**：未知来源单位、仪器检出阈值及多源权威排序需依据原始实验记录或字典明确；离群点与歧义日期仅作透明标记，最终取舍由研究者裁定。
