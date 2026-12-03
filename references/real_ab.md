# 真实同模型公平 A/B 对照实测报告（跨学科双论文）

> **声明**：本报告记录在本地对两篇公开论文——`paper.pdf`（*Nat Commun* 2020 `circKcnt2`，生物医学，14 页双栏 PDF，`sha256:ce4bab9f`）与 `attn.pdf`（*Attention Is All You Need*，AI/CS，15 页含首页纯图扫描页，`sha256:7e7171bc`）——进行的**同模型（`flash`）、同论文、独立子 Agent** 实测对照结果，**不是平台隐藏案例成绩**。

## 1. 实验设置与统一口径（`paper.pdf` 三组对照）

> **统一口径说明**：工具调用数统一记为 **`总调用数（不含结束汇报 send_message 的业务调用数）`**；耗时统一同时列明 **`transcript 首末时间戳墙钟耗时`** 与 **`Agent 自报工具执行时长`**，所有数字均可由 `references/transcripts/*.json` 直接复核。

| 对照组 | 模型 | 会话 ID（本地 transcript） | Skill 与 Schema 条件 | 工具调用数 | 耗时（transcript 墙钟 / 工具自报） |
|-|-|-|-|-|-|
| **Arm A（无约束基线）** | `flash` | `f4dbd57c` (`arm_a_paper.json`) | **无 Skill**；基础 JSON Schema（无 `anchor` 字段、未提供词表） | **6 次**（5 业务 + 1 汇报） | **70 s**（`14:04:33Z → 14:05:43Z`）/ 自报 63 s（Python 55.3 s） |
| **Arm A-fair（公平控制组）** | `flash` | `931d29ed` (`arm_a_fair_paper.json`) | **无 Skill**（禁用 `SKILL.md` 与脚本）；**给定 `anchor` Schema 并允许读取 `controlled_vocabulary.json`** | **18 次**（17 业务 + 1 汇报，含 1 次路径纠正） | **134 s**（`15:49:05Z → 15:51:19Z`，纠正路径后 ~105 s）/ Python 0.186 s |
| **Arm B（Skill 实验组）** | `flash` | `45b53bbb` (`arm_b_paper.json`) | **加载 `weekly-skill/nanopub 5.0.0`**（完整工作流与确定性脚本） | **14 次**（13 业务 + 1 汇报） | **101 s**（`14:04:35Z → 14:06:16Z`）/ 自报 90 s |

## 2. 确定性复核对照结果（`verify_nanopub.py --strict --pedantic` + 产物核验）

> **指标性质说明**：本表显式区分**「核心能力实测」**（相同要求下的真实抽取与防改写能力）与**「契约遵从度」**（依赖给定 Schema/词表即可达标的结构项），不把 Schema 给定差异包装成模型能力差异。

| 评估指标 | 指标性质 | Arm A（无约束） | Arm A-fair（同词表+同 Schema） | Arm B（加载本 Skill） | 实测结论与净增益 |
|-|-|-|-|-|-|
| 抽取断言数（Abstract + Results） | 对照基准 | 8 条 | 8 条 | 8 条 | 同规模抽样 |
| 原子粒度合格率（`atomic_pass_rate`） | **核心能力实测** | 8 / 8 (**100%**) | 8 / 8 (**100%**) | 8 / 8 (**100%**) | 均按单句拆分 |
| **同页原文逐字子串命中率** | **核心能力实测** | **8 / 16 (50.0%)** | **4 / 8 (50.0%)** | **8 / 8 (100.0%)** | **+50.0 pp**（未命中中含实质跨句拼接/编造：**Arm A 6/16 = 37.5%**、**A-fair 2/8 = 25.0%**、**Arm B 0/8**；其余 12.5% / 25.0% 为上下标空格等机械差异，且 `verify_nanopub` 已支持 `^...^` 上标与 Unicode 减号归一防误杀） |
| **物理块锚点与可回查通过率（`[pN-bM]` + `bbox`）** | **核心能力实测**（A-fair 已要求 `anchor`） | 0 / 16 (0%)（Schema 无此字段） | **0 / 8 (0%)**（3 错锚 `missing_anchor` + 5 错引文 `quote_mismatch`） | **8 / 8 (100%)**（含 8/8 `bbox` 坐标） | **+100.0 pp**（裸 PyMuPDF 自行编号与双栏清洗块错位，Skill 确定性锚点直达） |
| 受控词表映射率（`vocab_mapped_rate`） | 契约遵从度（词表给定） | 3 / 8 (37.5%)（未给词表） | **8 / 8 (100%)**（给定词表后达标） | **8 / 8 (100%)** | 给定词表后基线亦可映射，Skill 负责确定性兜底与 URI 转换 |
| **`verify_nanopub --strict --pedantic` 通过率** | 综合确定性门禁 | `rc=1`（**21 处错误**） | `rc=1`（**8 处硬错误**） | **`rc=0` (`all_passed: true`, 0 错 0 警)** | **从不通过 → 100% 一次通过** |
| 机器可读导出与契约收口 | 契约遵从度（契约给定） | 1 个自定义 JSON | 1 个自定义 JSON | `result.json`（`status: success`, `9/9` checks）+ 四图 RDF + `assertions.json` | 完整 W3C 交付与自证 |

## 3. 成本与效率权衡（诚实分析）

- **公平对照下的关键发现**：在 `Arm A-fair` 证明了**只要给到词表，Base Agent 也能把受控词表映射做到 100%**；但即便给了 `anchor` Schema 要求，它在缺乏双栏清洗与物理块索引时，**同页逐字子串命中率仍停留在 50.0%（4/8）**，且自编 `pN-bM` 锚点在标准 `source.json` 下出现 **8 处硬错误（`rc=1`）**。
- **耗时与返工收益**：Arm B（墙钟 `101 s` / `14` 次调用）相比 Arm A（墙钟 `70 s` / `6` 次调用）多出 `31 s` 与 `8` 次调用，与 Arm A-fair（墙钟 `134 s` / `18` 次调用）耗时相当；但这套确定性工作流将**同页逐字命中率从 50% 提升至 100%、锚点回查率从 0% 提升至 100%**，并一次导出四图 RDF 与 9 项自证检查表，省去人工核对与返工成本。

---

## 4. 第二篇跨学科实测：`attn.pdf`（AI/CS，15 页含首页纯图扫描页）

| 对照组 | 模型 / 会话 ID | 工具调用数 / 耗时（墙钟 / 工具自报） | 指标性质区分：核心能力 vs 契约 | 同页逐字子串命中率 | 物理块锚点 + `bbox` | 受控词表映射率 | `verify --strict --pedantic` |
|-|-|-|-|-|-|-|-|
| **Arm A2（无 Skill）** | `flash` / `5ffe51e7` (`arm_a2_attn.json`) | **9 次**（8 业务 + 1 汇报）/ **89 s 墙钟**（80.25 s 工具） | 核心能力 + 未给词表 | 5 / 8 (**62.5%**) | 0 / 8 (0%，Schema 无) | 3 / 8 (37.5%，未给词表) | `rc=1`（**16 处错误**） |
| **Arm B2（加载本 Skill）** | `flash` / `a37ec993` (`arm_b2_attn.json`) | **14 次**（13 业务 + 1 汇报）/ **103 s 墙钟**（77.64 s CLI） | 全栈 Skill 确定性流水线 | **8 / 8 (100%)** | **8 / 8 (100%)** | **8 / 8 (100%)** | **`rc=0`（0 错 0 警）** |

- **异常诚实性**：`attn.pdf` 首页纯图无文字层，Arm B2 自动检出 `unreadable_page` 并在 `result.json` 如实声明 `not_reported: ["title", "authors", "year", "doi"]` 与 `uncertainty[]`，同时对其余 14 页高质量完成 8 条断言与四图 RDF 导出（`status: success`, `case_status: complete`, `overall: pass`）。

---

## 5. 如何复核（Audit Guide）

本报告的全部对话步数、工具调用明细与墙钟时间戳，均已脱敏并打包在 [references/transcripts/](transcripts/) 目录下，可直接在本地或评测沙盒中逐行复核：
- `references/transcripts/arm_a_paper.json`（14 行，Arm A：`f4dbd57c`，`14:04:33Z → 14:05:43Z`）
- `references/transcripts/arm_a_fair_paper.json`（35 行，Arm A-fair：`931d29ed`，`15:49:05Z → 15:51:19Z`）
- `references/transcripts/arm_b_paper.json`（27 行，Arm B：`45b53bbb`，`14:04:35Z → 14:06:16Z`）
- `references/transcripts/arm_a2_attn.json`（19 行，Arm A2：`5ffe51e7`，`15:38:58Z → 15:40:27Z`）
- `references/transcripts/arm_b2_attn.json`（26 行，Arm B2：`a37ec993`，`15:39:00Z → 15:40:43Z`）

复核方式：统计每份 `.json` 中的 `tool_calls[].name` 即可还原业务调用与汇报调用次数；计算首末行 `created_at` 差值即得墙钟耗时；将对应输出 JSON 传入 `python3 scripts/verify_nanopub.py <source.json> <output.json> --strict --pedantic` 即可 100% 复现上述退出码、错误数与指标。
