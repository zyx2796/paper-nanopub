# 异常识别与处置手册（Failure Modes & Fallbacks）

| 异常类型 | 识别信号 | 处置动作 | 在 `result.json` 中的声明方式 |
|-|-|-|-|
| **加密或权限受限 PDF** | `ingest_source.py parse` 返回退出码 `2`，`quality.json` 含 `fatal: "encrypted"` | 不强行破解，调用 `make_result.py finalize --answers '{"status":"refused","status_reason":"encrypted PDF requires password"}'` 落盘并终止 | `status: "refused"`，`validate` 返回 `valid: true` |
| **扫描件 / 无文字层页面** | `unreadable_page` 告警，生成 `flagged_pages/page_N.png` | 有 `tesseract` 时自动 OCR；无 OCR 时跳过纯图页并在 `uncertainty[]` 注明缺失页码 | 已抽取断言全过 QA 后收敛 `status: "success"` 并在 `status_reason` 写明不确定项条数 |
| **证据跨图表（正文无数值）** | 正文仅提及结论而具体数值仅在图片内 | 仅抽取正文可证实的定性断言，将图内未提取数值写入 `uncertainty[]` | `confidence: "medium"` + `confidence_rationale` 说明 |
| **断言找不到支撑片段** | `verify_nanopub.py` 报 `missing_anchor` / `quote_mismatch` | 用 `ingest_source.py search` 重新检索原文确认；若确实无原文支撑则删除该断言，绝不编造 | 不得保留无锚点断言 |
| **断言与证据极性/数值冲突** | `verify_nanopub.py` 报 `polarity_conflict` 或 `assertion_number_unsupported` | 核对原文否定词与数值，修正 `predicate`/`polarity` 或补充对应原文块作为 `evidence` | 若原文自身前后矛盾，记入 `conflicts[]` |
| **来源元数据缺失** | 论文未报告年份/DOI/作者 | 检查首页及 `quality.json` 后，将确实缺失字段列入 `not_reported[]` | `not_reported: ["doi", "year"]` |
| **预算或时间临近上限** | 已消耗 >50 次模型请求或 >720 秒 | 立即对已抽取断言跑 `verify_nanopub.py` 与 `make_result.py finalize` | `status: "partial"`，写明已覆盖章节与待补范围 |
