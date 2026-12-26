# Master Fit 提交说明

## 好任务
将既有催化研究演示稿迁移至学术机构或会议指定 PPTX/POTX 模板时，常见问题包括母版/主题 XML 被破坏、占位符越界遮挡固定页眉页脚、负值柱状图刻度穿轴、表格竖线冗余以及图件拉伸变形。本技能面向高保真母版迁移与自动版面审验。

## 好作品
- 迁移主程 [migrate.py](scripts/migrate.py) 逐页映射版式并锁定母版、版式与主题字节哈希，自动移除幽灵占位符与禁止的 AutoFit 指令，保持图片畸变率 ≤ 2% 且为负值坐标轴设置 `LOW` 标签避让。
- 独立校验器 [preflight.py](scripts/preflight.py) 与 [render_check.py](scripts/render_check.py) 重开成品核验三线表、图表缓存与内嵌工作簿数值、WCAG 4.5:1 文字对比度、页码域及讲稿一致性。
- 通过 [workflow.py](scripts/workflow.py) 支持只读 `--inspect`、多形态契约绑定、自定义 PPTX 文件名别名映射与 `--finalize-values` 补值收口。

## 好效果
- 洁净室 `30/30` 单元测试与 `6/6` 故障探针全部通过，涵盖浅色母版白字自动纠偏、母版保护冲突拦截与损坏后置检出。
- 交付完整 `adapted.pptx`、`preflight.json`、`speaker_notes.md`、`evidence_map.json`、`reproduce.py` 与标准 `result.json`。
