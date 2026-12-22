# 译书流程完成审计

2026-10-19。当前可复用流程已完成：英文无 DRM EPUB、带文字层且版式规整的未加密 PDF，可由 Agent 按 skill 调用程序完成结构审阅、术语和样章、整书翻译、恢复、导出及交付验收。程序执行确定性操作，Agent 负责来源、语义和视觉判断；每本新书仍须通过自己的验收。

本结论针对用户要求的译书流程，不宣称原型路线图中的全部远期产品能力已实现，也不宣称任何输入或译文天然正确。

## 要求与当前证据

| 要求 | 现场核验与证据 | 结论 |
| --- | --- | --- |
| 可重复调用、知道完成标准与恢复入口 | 仓库 skill 与 `/Users/yim/.codex/skills/yushu-translate` 全文件字节一致；实际安装位置 validator 通过；operations、acceptance、recovery、revisions、migration 各分支均有调用和验收步骤 | 完成 |
| 给支持的源书，完成结构→分析→术语→样章→整书 | 重新只读查询 EPUB/PDF 两个真实模型书库：全部相关 job completed；分别 22/22、23/23 可译块有合法当前译文；11/12 个有效术语；真实成功模型调用 6/4 次 | 完成；代表性短书证据，非全部版面的保证 |
| 原任务恢复、保留已完成成果 | EPUB 原整书 job 暂停 33% 后恢复；PDF 原 job 暂停 50%，实际服务退出/重启后恢复；首章全部块与修订保持相同。分块失败、检查点失配、有限修订和提交失败由对应回归测试覆盖 | 完成；受控重启与故障注入结论分开 |
| 支持内容完整进入中文 EPUB | 重新运行实际 audit CLI 检查最终文件：EPUB passed；PDF passed_with_limitations。表题、代码、图片、MathML、表格、脚注和内部链接有完整检查及篡改反例 | 完成；限制见下 |
| 语义及实际视觉验收 | 两本样书已有逐段原文/译文复核；本次只在逐字段比对一致后复用对应证据。浏览器预览实际打开包内 XHTML/CSS/资源并点击目录/脚注；迁移结果两章本轮重新查看 | 完成；浏览器滚动预览不代表所有原生阅读器分页 |
| 发现问题后定向修复、保留版本并可退回 | 表题缺译曾真实阻止验收，升级并仅补一块后重验；定向修订跨两章原子追加，过期请求 409，实际回退恢复全部文本且未选块不变 | 完成 |
| 未翻译前的源结构修复与回退 | reparse-book 实际重建独立旧解析库，再用备份恢复，全部业务表摘要回到原值 | 完成 |
| 已有译文后的源结构修复与回退 | migrate-book 在新目录重建；隔离旧解析现场保留 21 个真实译文及历史，列出 2 个缺失译文、3 个变化块和2个移除块。仅补这两块的真实 job 完成，1 次模型调用；原库全表摘要不变。服务实际停新库、同端口启动原库，HTTP 读回原结构与 21 个译文 | 完成 |
| 新迁移交付重新验收 | 23/23 文本、2 个代码、1 张图片核对；本轮对新增两块检查语义、点击两章目录查看图文；最终 passed_with_limitations，未决 0、确认缺陷 0 | 完成 |
| 范围外有明确结论，失败不会无限重试或伪装成功 | skill 明确 OCR、加密/DRM、其他语言、精确版式和代码执行边界；加密、无文字层、含大量无文字页的输入有拒绝反例。校验修订上限失败保留原任务和具体原因；audit 不允许人工豁免机器失败 | 完成 |
| 尊重现有书只验收约束 | 《代码的艺术》主库仍 209 jobs / 565 model_calls / 49790 revisions；原文/译文摘要及交付 EPUB 摘要与原证据一致 | 完成；该书本身仍未通过，未执行修复 |

自动测试：最终完整 369 项 unittest 通过；变更文件 ruff、全部 27 个源码模块 mypy 通过。隔离服务和预览均已退出，主阅读服务未重启。

## 证据入口

- [当前书库与文件核验](../.yushu-data/workflow-validation/completion-check.json)：真实 job、覆盖、术语、模型调用、交付摘要及原书保护核验。
- [EPUB 当前验收](../.yushu-data/workflow-validation/completion-epub-audit.json)、[PDF 当前验收](../.yushu-data/workflow-validation/completion-pdf-audit.json)、[迁移后当前验收](../.yushu-data/workflow-validation/completion-migration-audit.json)：均由本轮 CLI 从实际文件重新生成。
- [迁移前后与回退证明](../.yushu-data/workflow-validation/real-pdf/migration-proof.json)、[迁移清单](../.yushu-data/workflow-validation/real-pdf/migration-result/migration.json)、[新增译文和保留内容核对](../.yushu-data/workflow-validation/real-pdf/migration-result/content-review.json)、[新 EPUB 视觉复核](../.yushu-data/workflow-validation/real-pdf/migration-result/visual-review.json)。
- [完整迭代记录](translation-workflow-progress.md)、[原《代码的艺术》验收](art-of-code-delivery-acceptance.md)。

## 使用与边界

使用入口是已安装的 `yushu-translate` skill，例如“用译书流程把 `/absolute/path/book.epub` 翻译成中文，完成交付验收”。已有书先读进度，从首个未完成或失效的步骤继续。

本次 PDF 交付明确保留两项限制：图内英文不重绘；脚注文字和编号保留，但没有自动往返链接。EPUB 的结构化脚注已另行验证跳转与返回。列表导出为无序列表、PDF 重排和其他格式边界继续以 README 和逐书验收为准。支持输入出现漏句或误译，按缺陷处理，不改名为限制来放行。

《代码的艺术》仍有 5 处确认缺陷、289 条尚未逐项复核的记录（含重复和误报）。用户要求只验收，故未迁移、重译或重新导出；通用工具与流程验证不构成该书通过。其后续修复需另行执行，原报告保留准确的失败结论。
