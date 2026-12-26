# Label Proof｜催化科研图文字校改与双语排版

## 好任务

催化与材料表征图常含错别字、不规范单位、缺失上下标（如 `CO₂`、`10⁻³`、`μmol`）、需按确认词表整图转译的流程图，以及长标题换行与废弃阈值删除需求。细微的字符误差（如 `MAPs` 与 `MMPs`、`μ` 与 `m`、丢失负号或温度条件）或局部涂改误伤曲线、箭头端点，都会直接扭曲实验结论。

- **适用对象与场景**：已有静态科研位图（PNG/JPEG）或可编辑 SVG 图稿，配套 `case.json`、`task.md`、`capability_scope.json`、`font_rules.json` 与可选 `terms.json`/`terms.csv`，需完成定点纠错、确认词表整图翻译、中英双语排版、横版宽图公式修正及长标题双行重排与阈值清理，并输出真实更新后的图稿、`labels_check.json` 与 `result.json`。
- **明确边界**：严格以输入核准文字、词表和语言锁为准；不自行臆造专业术语译名，不因中文提问擅自翻译英文锁定图，不删减科学限定语，不伪造视觉读回或不存在的模型调用。

## 好作品

本 Skill 采用「只读盘点 → 修订计划与提示词编译 → 原生全画幅编辑（加清底逐字形精排兜底与 SVG 矢量通道） → 真像素审计与契约签收」四步闭环：

- **入口与文档分工**：[SKILL.md](SKILL.md) 锁定 4 条硬红线、4 大场景口径、原生改图提示词骨架与完整命令；[guides/typography_and_prompts.md](guides/typography_and_prompts.md) 提供符号码位表、双语断行与返修细则；[guides/contract.md](guides/contract.md) 与 [guides/domain.md](guides/domain.md) 说明合同映射与催化领域校验规则。
- **核心脚本职责**：
  - `scripts/measure.py`：只读盘点输入、解析 `capability_scope.json`（含 `requested_language_mode` 等多别名）与多段 `terms.json`（`confirmed_translations`、`keep_as_english`、`not_in_figure`）、脱敏读取 `resources.yaml`（保留 `EDIT`/`VISION` 与 `api_key_env` 指针）、校验文字与断行并编译 `edit_prompt.txt`。
  - `scripts/proofread.py` / `scripts/glyphs.py` / `scripts/pil_touchup.py`：生成坐标网格 `grid.png`、热力图 `diff_heatmap.png`、2×2 四象限与 3× 对比条；对局部改动（`≤45%` 且非词表全译）在 `[-4, 4]` 像素范围自动平移配准与边环中位色匹配后再外扩 10 px / 羽化 3 px 融合回原图，词表全译保留整幅候选；提供 `--clean` 清底板框外零像素锁定与按 Unicode Cmap 逐字形回退排字（简体中文 `NotoSansCJK*.ttc` 默认选 `index=2`）。
  - `scripts/observations.py` / `scripts/release.py` / `scripts/workflow.py`：兼容灵活格式的独立视觉读回（哈希省略自动绑定，过期哈希降级为告警并标 `visual_verified: false` 不死锁），原生支持嵌套/JSON Schema/平铺三类 `output_contract` 与 `--finalize-values`，并做独立磁盘重读核验。

## 好效果

以下全部为本机离线合成夹具实跑结果（`PYTHONDONTWRITEBYTECODE=1`），不代表或宣称官方隐藏案例得分：

- **全量单元测试**：`python3 -B -m unittest discover -s tests -v` 共运行 **102 项测试全部通过（102/102 OK，0 失败，0 跳过）**，覆盖四类核心场景（英文定点纠错、多段 `terms.json` 转中文与 `keep_as_english` 保护、横版宽图公式上下标与纵横比锁定、长标题两行平衡与阈值擦除）、平移+色偏配准羽化、`--clean` 逐字形 Cmap 排字与 `NotoSansCJK index=2`、可编辑 SVG、嵌套契约交付及 `--finalize-values`。
- **离线对抗探针**：`python3 -B verify/spec_probes.py` **6/6 全部通过**（覆盖语种冲突拦截、实验温度丢失拦截、非目标曲线重绘检出、过期读回哈希降级、篡改读回检出与错位裁片拦截）。
- **已知限制**：最终视觉审美、复杂纹理背景修复质量及真实读图准确性仍依赖运行环境实际挂载的图像编辑与视觉读取模型；无视觉读取工具时仅能完成语义与像素级校验，输出明确标记 `visual_verified: false`。
