---
name: label-proof
description: 校改催化、XPS 等表征谱图、TEM 电镜图与反应机理图中的文字，按确认词表翻译或中英双语排版，保留科学符号、曲线和标尺。支持全画幅位图编辑、可编辑 SVG 节点修订与终稿盲读核对。
---

# Label Proof｜催化与表征科研图文字校改

预算 **64 轮 / 900 秒**，预留最后 180 秒盲读和签收。
`/input` 只读。计划、网格、候选图、遮罩、裁片和过程证据放在 `/app/work`。
`/app/output` 只放合同交付物和 `result.json`，位图默认共 3 文件，另两份为 `figure.png`、`labels_check.json`。
合同未要求的 `report.md`、`audit.csv`、`reproduce.py` 留在 `/app/work/evidence/`。

## 一、盘点原图并逐处登记

```sh
BASE=/skills/weekly-skill; [ -d "$BASE/scripts" ] || BASE=.
python3 -B "$BASE/scripts/measure.py" --inspect
```

读 `case.json`、指定的 `task_file` / `task_path` 或 `task.md`、`capability_scope.json`、`font_rules.json` 和全部 `terms.json` / `terms.csv`。
核对 `figure_digest.md` 中脱敏的 `resources.yaml` 声明与 `inventory.json` 中的图幅、语种和警告。
按实图校正 `lettering.starter.json`，另存为 `/app/work/lettering.json`。先核对可见文字，再定修订范围。

- 以 `requested_language_mode`、`target_language`、`output_language` 和任务约束锁定语种，不随提问语言改图。
- `en` / `zh` / `preserve` 只保留指定版本与获准保留的专名。`bilingual` 遵守 `language_order`，默认中上英下。
- 多语种分版交付时，各版均从干净的 `original` 独立编辑，禁止在上一版上叠字。

| 场景 | 先核对什么 |
| --- | --- |
| `targeted_typo` | 面板、同名位置、大小写及温压、催化剂编号等限定语 |
| `glossary_translate` | 图题、轴标、图例和各流程节点的确认译名与保护词 |
| `formula_fix` | 宽图两端、公式上下标、正负号、价态及单位 |
| `long_title_and_delete` | 标题断行、待删阈值旁的括号、分隔符和穿框曲线 |

**流程图多实例台账**按每个可见节点登记独立 `tag + box`，`box` 为原图像素 `[左, 上, 宽, 高]`。
例如 A、B 面板各有一处 `Support`，需分行登记，逐框核对“载体”。英文保护词设 `action: "retain"`，可省略 `print`。
确认缺席的词设 `not_in_figure: true`，不给框、不入提示词。删除设 `"print": null`。
只有明确授权改某一处保护词时，才在带 `panel` 或 `box` 的该行加 `override_protected: true`，其余同名位置照旧保护。

```json
{"route":"G","edition":"en","scenario":"targeted_typo","protected_terms":["MOxs","XPS"],"marks":[
  {"tag":"a-oxide","panel":"A","box":[36,18,82,24],"was":"MOxs","print":"MMOs","override_protected":true},
  {"tag":"b-oxide","panel":"B","box":[360,18,82,24],"was":"MOxs","action":"retain"},
  {"tag":"b-xps","panel":"B","box":[360,54,68,24],"was":"XPS","action":"retain"}
],"bind":{}}
```

```sh
python3 -B "$BASE/scripts/measure.py" -p
```

核对 `proof.json` 中各行的 `action`、断行和 `scoped_overrides`。位图还要核对 `edit_prompt.txt`。
可编辑 SVG 设 `"route":"V"`，`tag` 对应原有 `<text>` 的唯一 ID。检查 `edited.svg` 的文字节点、路径和属性，转到第四步。

## 二、全画幅直改与挤字处理

PNG/JPEG 默认走 `G`。把干净原图与 `edit_prompt.txt` 交给可用的 `EDIT` 模型，完整 PNG 存为 `/app/work/edited.png`。
用下面的约束补充具体面板和框位，切勿把提示词、编号或引号印到图上。

> 只改所列面板或框内的指定字样。除另列目标外，其他同名字样逐像素不变。
> 保持原画幅、配色、坐标与刻度、旋转轴标方向、XPS 谱峰、TEM 标尺、引线和反应箭头端点。字重、颜色、基线依原稿。
> 删除时清掉仅属该项的孤立括号、逗号、斜杠和悬空引线，接续穿框曲线与底纹，不留残笔或白块。

**挤字按四步处理，逐步复核。**

1. 扣除节点边线、刻度、谱峰、标尺和引线所占区域，再借相邻安全留白。
2. 按语义平衡断行。数值与单位间留空格，`%` / `‰` / `°` 除外。数值与单位、化学式及统计项整体换行，行首避闭标点。
3. 用约 1.2× 行距，同级标签统一微缩，成图字号 ≥8 pt。双语次行小 1–2 pt 或用主行的 85%，两行居中成块。
4. 仍放不下就记录受限位置及取舍。禁止压图、压箭头、拉伸字形或删限定语。

逐码位辨清 `0/O`、`l/1`、`α/a`、`μ/µ`、`×/x`、`−/-`、`≤/<`、`°C/℃`、`′/'`，检查 `CO₂`、`Fe³⁺`、`10⁻³`、`cm⁻²`。
详见[排版与提示词](guides/typography_and_prompts.md)和[催化图校对规则](guides/domain.md)。

## 三、看终稿盲读，最多返修两轮

```sh
python3 -B "$BASE/scripts/proofread.py" --native-edit /app/work/edited.png --audit-only
cp /app/work/observations.template.json /app/work/observations.json
```

1. 先看 `pixel_audit.json` 指向的最终交付预览。若未另存预览，直接看候选图。结合 `diff_heatmap.png` 和 `audit_tiles/` 看全图。
2. 不看答案，逐条盲读 `audit_strips/` 的 3× 前后对比条。框外多留 12 px，检查邻接节点边框和箭头尖端。`review-3x/` 保留精确框。
3. 宽 ≥ 高的 1.8 倍时，另看 `margin-left.png`、`margin-right.png`，复核两端刻度、公式及边距。纵横比漂移超过 2% 要复查。
4. 按实际读图者填写 `canvas_review` 和 `via`（`vlm` 或 `human`）。编辑、保留项仅填 `observed_text`，删除项仅填 `erased`。有残笔填 `false`，看不清留 `null`。
5. 保留模板的终稿和裁片摘要，也可在刚核对完终稿后无哈希直签。缩放或合成后，旧候选摘要不能签收新图。抄完再与计划核对。

有缺陷只返修该处，锁定已通过区域。第 2、3 轮每次都重新审计、复制新模板并盲读。
仅在能力范围允许且小字反复失真时，才用 `--local-composite`、`--crop` / `--composite` 或 `--clean`。默认不自动局部拼贴。

```sh
python3 -B "$BASE/scripts/proofread.py" --repair-prompt "仅修复 A 区指数负号，保留谱峰和已通过标注" --round 2
# 仅在获准清底精排时使用以下两行
python3 -B "$BASE/scripts/proofread.py" --grid --step 50
python3 -B "$BASE/scripts/proofread.py" --clean /app/work/clean.png --audit-only
```

## 四、签收与异常处置

```sh
python3 -B "$BASE/scripts/proofread.py" --native-edit /app/work/edited.png --attest /app/work/observations.json
# SVG 通道单独运行 python3 -B "$BASE/scripts/proofread.py"
# 合同要求补充核实值时运行 python3 -B "$BASE/scripts/proofread.py" --finalize-values /app/work/contract_values.json
python3 -B "$BASE/scripts/release.py"
```

签收沿用审计时的输入和选项。清底时用 `--clean /app/work/clean.png` 替代 `--native-edit` 及其路径。
核对 `result.json` 中 `status == "completed"`、`blocking_defects == []`、`all_present`、`contract_valid` 和 `all_verified` 均符合要求。
位图盲读通过还要确认 `visual_verified == true`。仅在 `allow_text_only` 许可且显式传入 `--text-only` 时，可按语义与像素范围签收，视觉仍未核实。

| 异常 | 处置 |
| --- | --- |
| 无生图模型 | 有获准清底板可精排，可编辑 SVG 可改节点。缺可交图稿则记录阻塞，绝不伪造调用。 |
| 文字模糊、仅有 OCR 或读回过期 | 复核终稿再签。缺少可信读回时保留 `needs_review`，不拿计划代填。 |
| 词表与任务冲突 | 列明争议词、面板及来源，暂停该项，待核准后重编计划。 |
| 两轮返修后仍有缺陷 | 文件齐全且合同有效时如实交 `needs_review`，核查 `uncertainty` 和逐项缺陷。 |

退出码 0 也可能待复核。缺必要文件、绑定无效、图损坏、`grid_corr < 0.65` 或纵横比漂移超过 5% 均退出 2，按[契约规则](guides/contract.md)修正后重跑。
