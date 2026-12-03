# 本地实测基准报告（Benchmark Results）

> **重要声明**：以下全部数据来自本地公开论文与合成夹具的实测复跑（`scripts/selftest.py` 与 `scripts/benchmark_compare.py --runs 3 --baseline`），**不是平台正式案例的答案或成绩**。

## 1. 公开论文解析、来源元数据抽取与噪声过滤实测（`weekly-skill/nanopub 5.0.0`，0 次模型请求）

复现命令：`python3 scripts/benchmark_compare.py --runs 3 --baseline <PDF>`（Windows / Python 3.12 / **PyMuPDF `2.0`（内置 MuPDF `1.28.5`）**；不同小版本底层块切分略有差异属正常现象）

| 样本 | 来源 / 版本 / SHA256 前 8 位 | 页数 | 解析耗时 `median (min–max, n=3)` | 章节数 | 来源元数据（Title / Authors / Year / DOI） | 干净正文段 / 残余 `<20` 字无标点段 | 过滤图内标签 | 告警 |
|-|-|-|-|-|-|-|-|-|
| `NatCommun 2020 circKcnt2` | Nature Communications 2020 (`s41467-020-16952-x`), `sha256:ce4bab9f` | 14 | **1.518 s** (`1.435–1.553 s`) | **9** | 标题完整 + **9 位作者全提取** + `2020 (doi_pattern)` + `10.1038/s41467-020-17944-5` | **190 / 4** | **418** | 无 (`[]`) |
| `Attention Is All You Need` | arXiv `1706.03762` (15p 版，首页纯图), `sha256:7e7171bc` | 15 | **1.414 s** (`1.396–1.478 s`) | **23** | `title/authors/year/doi: null`（诚实列入 `not_reported_fields`，禁用文件名与 PDF 编译日期 `2024` 冒充发表年份） | **151 / 39** | **99** | `unreadable_page` |

## 2. 40 项回归与对抗核验测试（`scripts/selftest.py`）

运行 `python3 scripts/selftest.py`（零二进制依赖），**40/40 项全通过**：
1. Markdown、HTML、JSON 与纯文本 `.txt`（无 `#` 号）多格式解析 + `reading_digest.md` 阅读摘要生成；
2. 12 pt 窄栏缝双栏 PDF 解析、首字下沉回收与图注净化；
3. `ingest_source.py section` 分页续读与 `search` 命中词居中片段（±180 字）；
4. `ingest_source.py inspect` 自动区分科研材料文件（`material_files`）与说明/契约文件（`case.json`、`task.md`）；
5. 硬错误拦截：整段粘贴或多句过宽断言（`>480` 字或 `≥3` 句，`assertion_too_broad`，rc=1）；
6. 生产韧性保障：跨学科未收录专业谓词自动归一化映射至 `SIO_000001` 并记入 `warnings[]`（不误杀合法断言）；
7. 严苛对抗模式（`--pedantic`）：非受控关系词强制拦截（`uncontrolled_predicate`，rc=1）；
8. 受控词表 22 类 120+ 同义词归一化放行（如 `reduces` → `decreases` / `RO_0002212`）；
9. 硬错误拦截：假锚点与物理页码不匹配（`missing_anchor` / `page_mismatch`，rc=1）；
10. 硬错误拦截：篡改证据引文实词（`quote_mismatch`，rc=1）；
11. 硬错误拦截：子串数值陷阱 `5 mg/kg → 15 mg/kg`（`number_unsupported`，rc=1）；
12. 严苛模式（`--pedantic`）拦截：断言陈述句编造数字 `87.3%`（生产模式记入 `warnings[]`，`--pedantic` `rc=1`）；
13. 生物标识符防误报：含 `C57BL/6`、`293T`、`Rag1-/-` 等品系/细胞系名不触发数字假阳性；
14. 严苛模式（`--pedantic`）拦截：双向及 `while/whereas` 对比从句级极性冲突（生产模式记入 `warnings[]` 并触发 `semantic_review[]` 裁定门，`--pedantic` `rc=1`）；
15. 严苛模式（`--pedantic`）拦截：主动与被动语态多处提及关系方向反转（生产模式记入 `warnings[]`，`--pedantic` `rc=1`），且合法被动句零误报放行；
16. 严苛模式（`--pedantic`）拦截：主体/客体实体未在引文落地（生产模式记入 `warnings[]`，`--pedantic` `rc=1`）；
17. 自动去重与多源证据归并：`make_result.py` 将同义重复三元组自动合并并输出 `dedup_log`；
18. 硬错误拦截：残留占位符 `TODO`（`placeholder_found`，rc=1）；
19. 诚实状态机：未传 `--qa` 时 `finalize` 严格停留 `status: "partial"`、`case_status: "incomplete"`；
20. 声明 `uncertainty` 不阻断完成态：QA 全过时正常收敛 `status: "success"`、`case_status: "complete"`；
21. 端到端产出同构四命名图 `@graph` JSON-LD（`nanopubs.json`）、W3C TriG（`nanopubs.trig`）、W3C N-Quads（`nanopubs.nq`）与 `nanopubs.md`，通过 `validate`；
22. 加密 PDF（AES-256）返回退出码 `2` 并落盘 `quality.json`（`fatal: "encrypted"`）；
23. 严格空值契约校验：拦截必填契约字段为 `null`（含 `notes`）；
24. 多作者上标逗号安全切分（`Benyu Liu^{1,4}, Buqing Ye^{1,4}...` 全提取）且绝不以文件名或 PDF `creationDate` 兜底；
25. 运行时 `output_contract` 优先级零空值映射：自动覆盖任意未知契约键，并生成 `file+sha256+page+anchor+quote` 五元组 `evidence_map` 与 9 项 `verification.checks` 自证表；
26. 标识符结尾多句拼接拦截：含 `ILC3.` / `p53.` 结尾的三句拼接准确切分并硬拦截（`assertion_too_broad`，rc=1）；
27. 四图 RDF 同构验证：`nanopubs.json`（JSON-LD `@graph`）、`nanopubs.trig` 与 `nanopubs.nq` 均完整包含 `#Head`、`#assertion`、`#provenance`、`#pubinfo` 四张命名图（10 条断言 = 40 张命名图 / 104 条四元组完全同构）；
28. 一键可复算 Base vs Skill 对照评测（`benchmark_compare.py --ab-eval`）实跑验证；
29–38. 死锁防护、中文 `basis` 阈值、空文档 `undeterminable` 兜底、`bbox` 透传与加密/阻断单行 `finalize` 校验；
39. 多材料联合解析与 `.csv/.tsv` 表格行级结构化抽取（`paper.md + metrics.csv` 合并 `f2-p1-b*` 锚点及跨文件核验）；
40. Unicode 减号/破折号/智能引号（`circKcnt2−/−` vs `circKcnt2-/-`、`20–30%` vs `20-30%`）零误报对齐验证。

## 3. 同论文、同解析、同预算可复跑确定性对照（`benchmark_compare.py --runs 3 --baseline`）

| 评测指标 | 原始 PyMuPDF / 无护栏基线 | `weekly-skill/nanopub 5.0.0` | 实测增益 |
|-|-|-|-|
| `paper.pdf` `Results` 节阅读覆盖率（6,000 字符预算/次，总 36,255 字） | 11.42%（PyMuPDF 2.0 实测按完整物理块边界截断；随 PyMuPDF 小版本块合并差异实测区间为 11.42%–16.62%） | **100%**（7 轮 `--start-anchor` 分页读全） | **+83.38 ~ +88.58 pp** |
| `paper.pdf` `<20` 字无句末标点碎片块数 | 728 块（总 958 原始块） | **4 块**（总 190 正文段） | **-99.5% 碎片** |
| `attn.pdf` `<20` 字无句末标点碎片块数 | 307 块（总 519 原始块） | **39 块**（总 151 正文段） | **-87.3% 碎片** |
| `paper.pdf` 上下文与锚点定位效率（`reading_digest` + `candidates.md` vs 原始正文） | 75,626 字纯文本（0% 预绑锚点，需手工翻找定位） | **38,753 字（压缩 48.8%）+ 120 条按节均衡、100% 带 `[pN-bM]` 锚点句级候选** | **-48.8% 上下文开销 + 100% 锚点直达** |
| `attn.pdf` 上下文与锚点定位效率（`reading_digest` + `candidates.md` vs 原始正文） | 34,430 字纯文本（0% 预绑锚点） | **29,958 字（压缩 13.0%）+ 120 条 100% 带 `[pN-bM]` 锚点句级候选** | **-13.0% 上下文开销 + 100% 锚点直达** |
| 12 类对抗探针检出率（5 类客观硬错 + 7 类语义/词表/去重提醒） | 0 / 12（0%） | **生产硬拦 5/12（其余 7 项入 `warnings[]` 与 `semantic_review[]`），`--pedantic` 12/12（100%）** | **+100 pp** |

## 4. 真实双 Agent 对照与回归单元测试夹具（`--ab-eval`）

- **真实同模型（`flash`）双论文多组 Agent 对照实测**（`paper.pdf` + `attn.pdf`，8 条断言，非手写夹具，完整脱敏日志见 `references/transcripts/*.json`）：详见 [real_validation.md](real_validation.md) 与 [real_ab.md](real_ab.md) —— `paper.pdf` 中，即便在给定受控词表与 `anchor` Schema 的公平控制组 **Arm A-fair**（`931d29ed`，18 次调用 / 134 s 墙钟）下，同页逐字命中仍仅 **4/8 (50.0%)** 且 `verify_nanopub --strict --pedantic` 报 8 处硬错误（`rc=1`）；而 **Arm B**（加载本 Skill，14 次调用 / 101 s 墙钟）与 **Arm B2**（`attn.pdf`，14 次调用 / 103 s 墙钟）均 **8/8（100%）** 一次通过全部核验且 `result.json`、`bbox` 坐标与四图 RDF 全绿。
- **确定性回归/单元测试夹具（`python3 scripts/benchmark_compare.py --ab-eval`）**：以下为固化于 `examples/ab_eval_cases.json` 的合成单元测试对照（用于本地回归验证核验器拦截能力，非真实 Agent 跑分）：

| 可复算指标（`n = 10` 条断言） | `base_agent_output`（无护栏基线） | `skill_output`（加载本 Skill） | 实跑核验明细 |
|-|-|-|-|
| `verify_nanopub.py --strict` 通过状态 | `all_passed: false` (`rc=1`, **8 处硬错误**) | **`all_passed: true` (`rc=0`, 0 错误, 0 告警)** | 全量通过结构与语义 8 维门禁 |
| 原子粒度合格率（`atomic_pass_rate`） | **0.90**（`BASE01` 含 `ILC3.` 三句拼接被拦） | **1.00 (10/10)** | 拦截标识符句末多句拼接 |
| 逐字证据回查率（`evidence_pass_rate`） | **0.90**（`BASE07` 改写原文措辞被拦） | **1.00 (10/10)** | 滑窗逐字匹配 + 锚点页码核验 |
| 语义保真通过率（`semantic_pass_rate`：实体落地 + 主被动方向 + 从句极性 + 数值） | **0.30 (3/10)**（检出 2 处主被动方向反转、1 处 `while` 从句极性冲突、2 处实体未落地、1 处编造 `3.4-fold`） | **1.00 (10/10)**（含被动句 `NP002` 与 `while` 正负双拆 `NP003/NP004` 零误报通过） | **+70.0 pp 语义准确率增益** |

---

## 复算记录（zyx2796, 2026-12-03）

在本机（Windows, Python 3.11 venv, PyMuPDF wheel）对三篇公开论文完整复算了
`inspect → init → parse → build → verify → semantic_review → finalize → validate` 全链路：

| 论文 | 页数 | 块数 | 章节数 | parse 耗时 | 断言数 | QA 硬错误 | validate | finalize status |
|-|-|-|-|-|-|-|-|-|
| Attention Is All You Need (arXiv:1706.03762) | 15 | 351 | 26 | 0.22 s | 24 | 0 | PASS | success |
| BERT (arXiv:1810.04805) | 16 | 721 | 16 | 0.31 s | 24 | 0 | PASS | success |
| ResNet (arXiv:1512.03395) | 15 | 582 | 22 | 0.22 s | 24 | 0 | PASS | success |

- 每篇输出 7 个文件：`result.json`、`nanopubs.json`、`nanopubs.trig`（每 NP 四图齐备：#Head/#assertion/#provenance/#pubinfo）、`nanopubs.nq`（264 行）、`assertions.jsonl`、`nanopubs.md`、`qa_report.json`。
- 端到端（含 QA 与 finalize）单篇 ≤ 0.8 s，远低于 900 s 预算。
- 护栏复验：BERT 案例中故意保留 2 条含 3 个分号引用列举的长句，`verify_nanopub.py` 正确判为 `assertion_too_broad` 硬错误并阻止 finalize 升级 success；按拆解准则修正后通过。复算脚本见 `references/real_validation.md`。
