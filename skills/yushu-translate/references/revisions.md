# 已有译文定向修订与回退

用于源结构正确、已有译文需要纠正的段落、标题、表题、表格或脚注。完整译书授权内的常规校对可执行；仅验收任务记录问题后结束。原文块拆分、合并、章节角色错误走[结构恢复](recovery.md)，此入口不改源结构、不请求模型。

## 核实与形成修改批次

1. 读取 `GET /api/books/{book}`、受影响章节 `GET /api/sections/{section}` 和 `GET /api/blocks/{block}/revisions`。核对原文、现有译文、`translation_revision_id`；历史列表的 `id` 是修订 ID，`revision` 是块内版本序号，二者不可混用。保存旧值及修订原因。
2. 先结束本书 queued/running/paused 任务，再修订。结构须已确认；每个受影响章节的可译块须已有完整译文。若尚有缺译，先处理原任务或补译；不要用修订接口伪造完成。
3. 对同一标题在目录正文、章首、索引中的所有出现，逐一核对它们确实指向同一内容，再把需要修改的块放进同一批次。普通正文中的同词不自动替换。导航标题由程序从正文标题派生，修改后读回 `translated_title` 并核对导出。
4. 提交完整目标块译文，保留其中已有代码字面量、`[[math:...]]`、脚注 token 和表格制表符/换行；程序将全部受影响章节合并校验当前术语与内容契约。未编辑块的既有契约错误也可能使请求失败，按具体错误扩充合理修复范围，不降低校验。

在本书目录保存 `revision-request.json`（示例 ID/整数替换为真实响应值）：

```json
{
  "reason": "说明原文依据、原译问题和选定译法",
  "edits": [
    {
      "source_block_id": "从章节响应取得",
      "expected_revision_id": 123,
      "translated_text": "经过原文对照的完整修订文本"
    }
  ]
}
```

在项目根目录，沿用[调用手册](operations.md)核实的服务和 book ID：

```sh
curl --fail-with-body --silent --show-error \
  -H 'Content-Type: application/json' \
  --data-binary @'/absolute/path/revision-request.json' \
  "$yushu_url/api/books/$yushu_book_id/revisions" \
  --output '/absolute/path/revision-response.json'
```

响应 `changes` 给出 `source_block_id`、`previous_revision_id`、`revision_id`。整批原子提交，任何块版本冲突或任一章校验失败都不写入；相同文本为无操作，列在 `unchanged_block_ids`。仅被修改块追加历史，原文、其他译文和章节摘要保持不变；既有风险保留，不能因修订成功便视为风险关闭。`manual-correction` 来源及 reason 留在修订历史中。

## 验收与异常

- 读回章节和历史：目标文本正确，修订 ID 与响应一致，未选块修订指针不变。人工核查语义、术语及章摘要是否仍准确。校验只证明结构/确定性契约，不证明译法语义正确。
- 保存请求、响应和校对证据，重新导出到新文件，按[交付验收](acceptance.md)重验正文、目录/索引、视觉及受影响风险；旧快照的验收结论失效。
- 409：读取错误及最新状态。版本已变时重新比较，不把 expected_revision_id 替成新值就盲重试；契约错误时修正内容，活动任务则等其结束。
- 响应丢失：先读回目标块与历史，比对文本、版本和 reason，确认是否已提交。旧 expected_revision_id 的重试不会重复覆盖成功修订。
- 修订后不恢复可能覆盖这些块的旧失败任务。程序拒绝恢复停止后出现定向修订的待处理章节；整书已经完成的章节不受此保护阻挡，缺失块任务仍受提交前版本检查保护。先核实剩余缺译，再选择补译流程；主动重译属于另一项明确的修改范围。

## 回退

用同一接口、当前修订 ID 作 expected_revision_id、原响应的 previous_revision_id 作 restore_revision_id：

```json
{
  "reason": "回退本次修订，并说明原因",
  "edits": [
    {
      "source_block_id": "相同块ID",
      "expected_revision_id": 124,
      "restore_revision_id": 123
    }
  ]
}
```

`restore_revision_id` 必须属于同一个块；它与 translated_text 二选一。回退追加新版本，保留修改前后所有历史；响应会记录恢复来源。回退同样验证当前整章契约，术语或源结构已变化时可能被拒绝，此时按新事实校对，不能强行重指旧版本。

恢复完成的证据是重新读取的文本与预期一致、其他块未变、重新导出验收通过。不能只凭 HTTP 200 或历史记录仍存在宣称恢复成功。
