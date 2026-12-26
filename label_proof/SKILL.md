---
name: label-proof
description: 面向催化与材料科研图的定点校字、确认词表翻译、中英双语排版与科学公式上下标保真；支持原生全画幅生图直改、清底板逐字形精排兜底、可编辑 SVG 修改与真像素核验交付。
---

# Label Proof｜催化科研图文字校改与双语排版

原件 `/input` 只读，中间产物放 `/app/work`，最终交付写 `/app/output`（默认洁净 3 文件：`figure.png`、`labels_check.json`、`result.json`）。预算 64 轮 / 900 秒，预留最后 180 秒做真图复核与合同签收。

## 零例外四条红线

1. **语言锁独立于题面语种**：先查 `capability_scope.json`（`requested_language_mode` / `target_language` / `output_language`）与 `case.json`。中文题面要求改英文错字时必须锁定英文；反之 `requested_language_mode: "zh"` 必须锁定中文。
2. **字符码位与限定语零篡改**：逐字符复制核准文本，严区分 `µ` (U+00B5) 与 `μ` (U+03BC)、`−` (U+2212) 与 `-`、`×` 与 `x`、`′` 与 `'`、`°C` 与 `℃`、`CO₂` 与 `CO2`。绝不删减温度、压力、催化剂代号或样本量等限定语。
3. **词表例外与缺席项严格分流**：多段 `terms.json` 中的 `keep_as_english` / `protected_terms` 专名缩写原样保留，不得擅译；原图未出现的词条标 `"not_in_figure": true`（仅入清单，严禁补画）。
4. **实看真图、拒绝造假**：`observations.json` 只能填写从最终像素实际读出的文字或确认已擦净的结果，严禁拿计划文本冒充视觉读回。

---

## 第 1 步：只读盘点输入与可用工具

```sh
BASE=/skills/weekly-skill
[ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/measure.py" --inspect
```

- 盘点仅写 `/app/work`（`figure_digest.md`、`inventory.json`、`lettering.starter.json`），空目录也返回 `0`。支持 `-i/--input`、`-w/--work`、`-o/--output`。
- 通读 `/input/task.md`、`case.json`、`capability_scope.json`、`font_rules.json`、`terms.json`/`terms.csv` 与脱敏 `resources.yaml`（保留 `EDIT`/`VISION` 能力标识及 `api_key_env` 等环境变量名，屏蔽真实密钥）。

## 第 2 步：对照原图编写修订计划并编译指令

严禁直接把未核对的 `lettering.starter.json` 当终稿提交。通读原图和任务后编写 `/app/work/lettering.json`，同名多处用 `panel` 或独立像素框 `[左, 上, 宽, 高]` 消歧：

```json
{
  "route": "G",
  "edition": "en",
  "scenario": "targeted_typo",
  "marks": [
    {"tag": "rate", "was": "Rtae at 320 K", "print": "Rate at 320 K", "qualifiers": ["320 K"]}
  ],
  "bind": {}
}
```

| 场景 (`scenario`) | 核心要求与排版口径 |
| --- | --- |
| `targeted_typo` | 保持锁定语种与周围标签，只改指定位置的拼写错字，保留全部实验条件与面板字母。 |
| `glossary_translate` | 按编号词表逐项译完图题、节点、轴标与图例；原样保留 `keep_as_english` 专名缩写，缺席词标 `not_in_figure: true`。 |
| `formula_fix` | 严守横版宽图原纵横比与轴刻度，逐字核对上下标、电荷、正负号与希腊字母（如 `CO₂`、`10⁻³`、`μmol`、`±`、`≤`）。 |
| `long_title_and_delete` | 长标题按语义平衡排成两行（数值与单位、化学式、`(n = 6)`、`p < 0.05` 不可拆行）；删除项设 `"print": null`，补齐底纹不留残影。 |

双语版设 `"edition": "bilingual"` 并遵循指定 `language_order`（未指定时默认中文在上、英文在下，同对象成对排版，不新增多余语言版本）。执行编译生成提示词与排版预算：

```sh
python3 -B "$BASE/scripts/measure.py" -p
```

检查 `/app/work/proof.json` 与 `/app/work/edit_prompt.txt` 后进入改图。详见 [排版与提示词规范](guides/typography_and_prompts.md)。

## 第 3 步：执行改图（原生直改为主，清底精排兜底）

### 主通道：原生全画幅生图编辑（默认，无需预估框）
将**干净原图**与 `/app/work/edit_prompt.txt` 一并交给环境挂载的 `EDIT` 图像编辑模型，保持原始画幅、配色、曲线与箭头端点不变，将返回图存为 `/app/work/edited.png`。可直接按以下骨架校对发给生图模型的指令：

> 编辑所附科研原图，严格保持原画布比例、曲线、数据点、箭头方向、色块、轴刻度及未列文字完全不变。仅执行以下编号修订（不要把编号或引号印入画面）：1. 将 [方位/面板对象] 处原文字「原文」精确替换为「核准文字」（保持同级字体、字重、颜色与基线，按规定分行）；2. 删除 [方位] 处「待删文字」并自然延续周围底纹与网格线，不留浅色残笔。最终画面仅保留 [目标语种] 及明确豁免的英文缩写 [列表]，严禁擅自增译或添加水印。

### 兜底通道 A：清底板 + 逐字形 Pillow 精排（小号上下标或中文难字返修失败时启用）
若原生编辑反复把小号公式（如 `CO₂`、`10⁻³`、`μ`）或密集汉字画糊，先用坐标网格测框，再让生图模型**仅擦除目标旧字并补齐背景（不写新字）**存为 `/app/work/clean.png`，由脚本锁定框外零像素变动并按 Unicode Cmap 逐字形排字（简体中文对 `NotoSansCJK*.ttc` 默认选 `index=2`，支持显式 `font_index` 覆盖）：

```sh
python3 -B "$BASE/scripts/proofread.py" --grid --step 50
python3 -B "$BASE/scripts/proofread.py" --clean /app/work/clean.png --audit-only
```

### 通道 B：可编辑 SVG（原件为 `.svg` 时启用）
在 `lettering.json` 设 `"route": "V"`，按精确节点 ID 替换 `<text>`/`<tspan>` 并回读 XML，保持矢量可编辑且非目标路径字节不变。

## 第 4 步：真像素审计、定向返修与按合同签收

```sh
python3 -B "$BASE/scripts/proofread.py" --native-edit /app/work/edited.png --audit-only
```

- **自动配准与防接缝**：非词表全译、且 `capability_scope.json` 未禁止局部合成（非 `model_only`）且通道差 `>12` 的变更面积 `≤45%` 时，脚本自动在 `[-4, 4]` 像素内平移配准并做边环中位色匹配，外扩 `10 px`、内羽化 `3 px` 融合回原图；词表全译、大面积改动或禁用合成时保留整幅候选。
- **打开对比视图逐字复核**：查看 `/app/work/diff_heatmap.png`、`audit_tiles/` 四象限与 `audit_strips/`（以及 `review-3x/`）3 倍对比条（上为原图、下为成图），对照原词表逐字抄读。
- **告警与硬门槛**：仅 `grid_corr < 0.65`、宽高比漂移 `>5%` 或缺必交图阻断交付；分场景参考线（`glossary_translate` `0.78/0.85`、`long_title_and_delete` `0.84/0.90`、其余 `0.88/0.92`）与 `2 px` 边墨作为复核告警写入 `warnings[]`，不误杀合格图稿。
- **最多 1–2 轮定向返修**：发现残影或个别错字时生成返修指令，针对最新图稿只修缺陷区并复跑 `--audit-only`：

```sh
python3 -B "$BASE/scripts/proofread.py" --repair-prompt "修正标题中缺失的下标 ₂，其余已通过区域保持不变" --round 2
```

- **写入实读记录并签收发布**：有视觉工具时将实读内容写入 `/app/work/observations.json`（推荐 `{"canvas_review": "vlm", "readings": [{"tag": "...", "observed": "...", "via": "vlm"}]}`，也兼容列表或 `rows`/`checks` 对象，哈希省略自动绑定当前交付图，过期哈希降级为告警并标 `visual_verified: false` 而不会死锁）；无视觉工具时自动尝试本地 Tesseract 或按语义与像素范围诚实签收（`visual_verified: false`）：

```sh
python3 -B "$BASE/scripts/proofread.py" --native-edit /app/work/edited.png --attest /app/work/observations.json
# 若走清底精排通道：python3 -B "$BASE/scripts/proofread.py" --clean /app/work/clean.png
# 若环境无视觉读取工具：python3 -B "$BASE/scripts/proofread.py" --native-edit /app/work/edited.png
```

如 `result.json` 的 `output_contract_check.needs_agent_mapping` 非空，补写 `/app/work/contract_values.json` 后运行 `--finalize-values` 并用 `release.py` 复验：

```sh
python3 -B "$BASE/scripts/proofread.py" --finalize-values /app/work/contract_values.json
python3 -B "$BASE/scripts/release.py"
```

确认 `/app/output/figure.png`、`labels_check.json`（含 `case_id`、`labels`、`all_verified`、`verified_count`、`visual_verified`）与 `result.json`（`status: "completed"`、`contract_valid: true`）全部核验一致后再交付。详见 [契约与交付规则](guides/contract.md)。
