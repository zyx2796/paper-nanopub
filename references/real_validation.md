# 本地真实材料端到端验证报告（Real Validation）

> **声明**：本报告仅记录本机使用公开论文 PDF 与合成异常夹具运行完整流水线的实测行为，**不是平台成绩或官方隐藏案例结果**。

## 1. 测试材料与版面覆盖（Python 3.12 / PyMuPDF `2.0`，内置 MuPDF `1.28.5`）

| 样本 | 来源 / 类型 | 页数 | 章节数 | 正文段 / 过滤标签 | 句级候选 (`candidates.md`) | 解析耗时 median | 来源元数据与告警 |
|-|-|-|-|-|-|-|-|
| `paper.pdf` | *Nat Commun* 2020 (`circKcnt2`, 12pt 窄栏双栏 PDF) | 14 | 9 | 190 / 418 | **120 条** (`CAND0001..`) | 1.464 s | 标题 + 9 位作者 + `2020 (doi_pattern)` + DOI 全出，告警 `[]` |
| `attn.pdf` | arXiv `1706.03762` (15p 版，首页纯图) | 15 | 23 | 151 / 99 | **120 条** (`CAND0001..`) | 1.421 s | `title/authors/year/doi: null`（诚实列入 `not_reported_fields`），`unreadable_page` |
| `enc.pdf` | AES-256 加密 PDF（无密码） | — | 0 | 0 / 0 | 0 | <0.1 s | 退出码 `2`，`quality.json` 写明 `fatal: "encrypted"` |

## 2. 关键能力实测结论

1. **句级候选预抽（`candidates.md`）**：从正文高信号段落自动切分出带 `[pN-bM]` 锚点、页码、章节与数值提示的逐字原句，直接消除手工复制时的截断、错页与改词误差。
2. **动态契约与类型强转（`examples/result.example.json`）**：在 `claims (array)`、`evidence_map (object)`、`provenance_and_changes (object)`、`unanswered_parts (array)`、`deliverable (string)` 契约下，5/5 键类型与内容全部一次对齐，`verification.checks` 9 项全绿，`nanopubs.json` / `.trig` / `.nq` 经 `rdflib` 解析 100% 四图同构。
3. **字节级确定性复现**：同文件两次运行 `ingest_source.py parse`，`source.json` SHA256 完全一致（耗时字段 `elapsed_s` 仅写入 `quality.json`）。

## 3. 已知边界与局限

- **纯图表格/扫描页**：当论文首页或结果页为无文字层图片（如 `attn.pdf` 第 1 页）且沙箱未安装 `tesseract` OCR 时，本 Skill 坚持跳过并记入 `uncertainty[]`，绝不以文件名或 PDF 编译年份冒充论文元数据。
- **跨图表数值**：若某定量指标仅绘制在柱状图/折线图内而正文未写具体数值，仅抽取正文可证实的定性断言并标注 `evidence_type: "figure_or_table_observation"`。
- **本地草稿定位**：导出的 JSON-LD / TriG / N-Quads 遵循 W3C Nanopublication 四图结构，属本地可机读草稿（未向外部 Nanopub 服务器签名注册）。

---

## 复算清单（zyx2796, 2026-12-03）

复算步骤（Windows 本地，单篇 attention 示例）：

```bash
python3 scripts/ingest_source.py inspect --input-dir input --out work/case_brief.json
python3 scripts/make_result.py init --case input/case.json --out output/result.json
python3 scripts/ingest_source.py parse input/attention.pdf --out work/source
# 基于 work/source/candidates_scaffold.json 起草 work/nanopubs_raw.json（逐字引文 + 锚点）
python3 scripts/verify_nanopub.py work/source/source.json work/nanopubs_raw.json --out work/qa_report.json --strict
# 对 warnings 逐条裁定写入 work/semantic_review.json（accept/fix/drop + basis）
python3 scripts/make_result.py finalize --case input/case.json --source work/source/source.json \
  --nanopubs work/nanopubs_raw.json --qa work/qa_report.json \
  --semantic-review work/semantic_review.json --out output/result.json
python3 scripts/make_result.py validate --case input/case.json --result output/result.json
```

三篇论文（attention / bert / resnet）均复现 `status: success`，validate 全过；
provenance 提取（title/year/DOI 缺失诚实声明）、四图 TriG/N-Quads 结构、
assertion_too_broad 拦截等行为与本文档描述一致。
