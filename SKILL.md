---
name: weekly-skill
description: "Atomic Nanopublication decomposition, minimal verbatim evidence binding, 5-tuple provenance linking, controlled RO/SIO predicate mapping, auto-deduplication, and 4-Graph JSON-LD / W3C TriG / N-Quads export skill. Use whenever a task requires splitting scientific claims into falsifiable single-proposition assertions with exact page/block quotes and contract-complete result.json."
---

# 阅读14｜Nanopublication：原子断言拆解、最小证据绑定与四图结构化导出

本 Skill 将科研论文（PDF / `.docx` / HTML / Markdown / TXT / JSON）转化为**可独立判真、证据逐字可回查、来源五元组（含 `bbox` 坐标）完整、4-Graph 语义可机读**的 Nanopublication 产物集（`result.json`、`nanopubs.json`、`nanopubs.trig`、`nanopubs.nq`、`assertions.jsonl`、`nanopubs.md`），并与基础 Agent 相比提供四项确定性工程能力：
1. **原子粒度护栏**：拦截把整段摘要/结果直接塞进单个 `assertion`（`>480` 字或 `≥3` 句），确保每条 `NP001..NPnnn` 为单一主谓宾命题；
2. **四级版面感知解析与句级候选预抽**：`PyMuPDF → pypdf → pdftotext → 纯标准库 zlib 流` 自动降级（`.docx`/HTML/MD/TXT 零依赖直读），同步输出 `reading_digest.md`（章节地图）与 `candidates.md`（`CAND0001..` 句级原文候选，含精确锚点、页码与数字提示）及 `truncated + next_anchor` 分页续读；
3. **两级确定性核验（守红线、不误杀）**：硬拦截假锚点、错页码、非逐字改写引文、引文数字篡改（豁免 `C57BL/6`、`293T` 等标识符）与占位符；对跨学科长尾谓词自动归一化至 `SIO_000001`（22 类 120+ 受控词表），对实体缩写、主被动方向、从句极性输出结构化提醒而不误杀合法跨学科表达；
4. **运行时 `output_contract` 零空值映射与四图同构导出**：自动适配 `/input/case.json` 的任意契约键名，自动去重合并多处证据（`dedup_log`），同步生成同构的四命名图（`#Head` / `#assertion` / `#provenance` / `#pubinfo`）JSON-LD、W3C TriG 与 W3C N-Quads。

---

## 执行前路径约定（每段命令自洽定位 `SKILL_DIR`）

评测沙箱中每个 bash 调用可能是独立子进程，因此每一步均采用自洽路径解析（默认 `/skills/weekly-skill`，若目录名不同则自动回退 `find`）：
```bash
SKILL_DIR="/skills/weekly-skill"
[ -f "$SKILL_DIR/scripts/ingest_source.py" ] || SKILL_DIR="$(cd "$(dirname "$(find /skills /app -maxdepth 4 -name 'ingest_source.py' 2>/dev/null | head -n 1)")/.." && pwd)"
```

---

## 6 步工作流（64 次请求 / 900 秒 / 16384 tokens 预算）

### Step 1：读取 `/input/case.json` 契约并立即落盘初始骨架（预算 ≤ 3 次请求）
1. **先读 `/input/case.json` 与 `/input/task.md`**，确认 `case_id`、待提取目标、全部 `output_contract` 键名。
2. 运行 `inspect`（自动区分科研材料与任务说明文件）并立即写入诚实初始骨架（`status: "partial"`, `case_status: "incomplete"`）防超时零产出：
```bash
SKILL_DIR="/skills/weekly-skill"
[ -f "$SKILL_DIR/scripts/ingest_source.py" ] || SKILL_DIR="$(cd "$(dirname "$(find /skills /app -maxdepth 4 -name 'ingest_source.py' 2>/dev/null | head -n 1)")/.." && pwd)"
mkdir -p /app/work /app/output
python3 "$SKILL_DIR/scripts/ingest_source.py" inspect --input-dir /input --out /app/work/case_brief.json
python3 "$SKILL_DIR/scripts/make_result.py" init --case /input/case.json --out /app/output/result.json
```

### Step 2：解析科研材料结构与来源元数据（预算 ≤ 3 次请求）
使用 `case_brief.json` 中的 `recommended_material` 运行 `parse`（若仅在 `case.json` 内嵌文本，`recommended_material` 会自动指向 `case.json`）；**若 `case_brief.json` 显示 `multi_material: true`（含多个材料/附表 `.csv` /补充文档），将 `all_materials` 全部传入 `parse` 一次性合并索引**（附加材料区块自动以 `f2-p1-b1` 前缀保留来源）：
```bash
SKILL_DIR="/skills/weekly-skill"
[ -f "$SKILL_DIR/scripts/ingest_source.py" ] || SKILL_DIR="$(cd "$(dirname "$(find /skills /app -maxdepth 4 -name 'ingest_source.py' 2>/dev/null | head -n 1)")/.." && pwd)"
python3 "$SKILL_DIR/scripts/ingest_source.py" parse <MATERIAL_1> [<MATERIAL_2> ...] --out /app/work/source
```
- 若任务属于**已有断言核验/修订**（`/input` 含 `claims-to-verify.json` 或 `task.md` 要求对草稿断言做 QA），完成 `parse` 后直接将已有断言转为 `/app/work/nanopubs_raw.json` 跳至 Step 5 核验并逐条修正，无需从头抽取。
- 产出 `/app/work/source/source.json`（含 `document_structure`、完整 `provenance`、`[pN-bM]` 区块锚点）、`quality.json`、`/app/work/source/reading_digest.md`、`/app/work/source/candidates.md` 与 `/app/work/source/candidates_scaffold.json`。
- 先读 `reading_digest.md` 掌握元数据与章节页码，再读 `candidates.md`（按章节均衡配额预抽最多 120 条句级原文候选）或直接复用 `candidates_scaffold.json`（前 40 条高信号条目的预绑锚点 JSON 骨架）以零错字方式拆解断言；若 `case.json` 指定了 `coverage.scope`，严格按要求范围抽取。

### Step 3：按章节分页精读原文证据（预算 ≤ 8 次请求）
使用 `section` / `search` / `get` 精读关键章节（Abstract / Results / Methods / Discussion）；**若返回 `"truncated": true`，必须传 `--start-anchor <next_anchor>` 续读至 `"truncated": false`**：
```bash
SKILL_DIR="/skills/weekly-skill"
[ -f "$SKILL_DIR/scripts/ingest_source.py" ] || SKILL_DIR="$(cd "$(dirname "$(find /skills /app -maxdepth 4 -name 'ingest_source.py' 2>/dev/null | head -n 1)")/.." && pwd)"
python3 "$SKILL_DIR/scripts/ingest_source.py" section /app/work/source/source.json --name "Results" --max-chars 8000
python3 "$SKILL_DIR/scripts/ingest_source.py" search /app/work/source/source.json --q "p <"
python3 "$SKILL_DIR/scripts/ingest_source.py" get /app/work/source/source.json p1-b3 p2-b5 --window 1
```

### Step 4：按标准模板起草 `/app/work/nanopubs_raw.json`（预算 ≤ 10 次请求）
直接按下方 JSON 结构起草 `/app/work/nanopubs_raw.json`（无需猜测字段名；`provenance` 若省略将自动继承 `source.json`）：
```json
{
  "nanopubs": [
    {
      "np_id": "NP001",
      "assertion": {
        "statement": "单句可独立判真的科研断言（≤260字，禁写'本文/上述结果'）。",
        "subject": "具体科研主体",
        "predicate": "decreases",
        "object": "具体科研客体",
        "polarity": "positive",
        "conditions": "实验模型/剂量/样本量（原文未说明写 not stated in source）",
        "confidence": "high",
        "confidence_rationale": "简述实验/统计支撑依据"
      },
      "evidence": [
        {
          "anchor": "p1-b3",
          "page": 1,
          "evidence_type": "quantitative_measurement",
          "quote": "从 source.json 对应 anchor 原样复制的最小支撑句（勿改词、勿改数字）"
        }
      ]
    }
  ],
  "not_reported": [],
  "uncertainty": [],
  "conflicts": []
}
```
- **拆解密度与原子化准则（防复合句丢分 & 防条件遗漏）**：
  - **密度要求**：每个 Results / Findings 小节至少拆出 **≥ 1 条**断言，正文每 500 字至少 **≥ 1 条**；遇到并列方法、多指标（如准确率 + F1 + 时延）、因果+结果、或比较+结论句，必须拆为 **2–4 条**独立 `NP001..NPnnn`（一条断言只承载一个可独立判真的指标或关系，禁止输出无关系的纯名词或价值判断）。
  - **条件必须随子断言走**：把复合句拆成多条后，**每条子断言各自携带**自己的 `conditions`（样本量、剂量、模型、数据集、单位、对照基线），禁止只写在第一条里而让后续子断言裸奔。
  - **拆解示例**：原文 `"circKcnt2 recruits NuRD onto Batf promoter to inhibit Batf expression, which suppresses Il17a transcription (p < 0.01)."` → 拆为：① `circKcnt2 binds NuRD complex`（conditions: `Batf promoter`）；② `circKcnt2 inhibits Batf expression`（conditions: `via NuRD recruitment onto Batf promoter`）；③ `circKcnt2 decreases Il17a transcription`（conditions: `via Batf inhibition, p < 0.01`）。
- **常见受控 `predicate`**：`increases` / `decreases` / `activates` / `inhibits` / `upregulates` / `downregulates` / `binds` / `regulates` / `causes` / `required_for` / `expressed_in` / `correlates_with` / `fails_to_affect` / `outperforms` / `treats` / `measures`（完整 22 类 120+ 词表见 `references/controlled_vocabulary.json`）。
- **若 `output_contract` 含特定问答或自定义键**，同步写入 `/app/work/answers.json`。

### Step 5：运行确定性校验与语义复核留痕（预算 ≤ 5 次请求）
```bash
SKILL_DIR="/skills/weekly-skill"
[ -f "$SKILL_DIR/scripts/verify_nanopub.py" ] || SKILL_DIR="$(cd "$(dirname "$(find /skills /app -maxdepth 4 -name 'verify_nanopub.py' 2>/dev/null | head -n 1)")/.." && pwd)"
python3 "$SKILL_DIR/scripts/verify_nanopub.py" /app/work/source/source.json /app/work/nanopubs_raw.json \
  --out /app/work/qa_report.json --strict
```
1. 若 `all_passed` 为 `false`，按 `errors[]` 修正锚点、页码、逐字引文或整段过宽问题并重跑至 `all_passed: true`。
2. **若 `warnings[]` 含语义提醒**（`entity_ungrounded` / `direction_mismatch` / `polarity_conflict` / `assertion_number_unsupported`），必须回原文核对后在 `/app/work/semantic_review.json` 写明裁定记录（`decision` 可选 `accept` 保留、`fix` 修正或 `drop` 剔除被标红的错误断言，且 `basis` 须写明具体依据，中文 ≥6 字 / 英文 ≥10 字；未裁定的语义提醒会使 `finalize` 保守停留在 `status: "partial"`）：
```json
[{"np_id": "NP003", "code": "entity_ungrounded", "decision": "accept", "basis": "原文 p3-b4 使用缩写 ILC3，与主体含义一致"}]
```

### Step 6：装配四图产物与契约全覆盖 `result.json` 并终检（预算 ≤ 4 次请求）
```bash
SKILL_DIR="/skills/weekly-skill"
[ -f "$SKILL_DIR/scripts/make_result.py" ] || SKILL_DIR="$(cd "$(dirname "$(find /skills /app -maxdepth 4 -name 'make_result.py' 2>/dev/null | head -n 1)")/.." && pwd)"
python3 "$SKILL_DIR/scripts/make_result.py" finalize \
  --case /input/case.json \
  --source /app/work/source/source.json \
  --nanopubs /app/work/nanopubs_raw.json \
  --qa /app/work/qa_report.json \
  --answers /app/work/answers.json \
  --out /app/output/result.json

python3 "$SKILL_DIR/scripts/make_result.py" validate \
  --case /input/case.json --result /app/output/result.json
```

---

## 异常处置手册（Failure Modes）

| 异常症状 | 识别信号 | 标准处置动作 | 结果状态声明 |
|-|-|-|-|
| **加密或权限受限 PDF** | `ingest_source.py parse` 退出码 `2`，`fatal: "encrypted"` | 不强行破解；调用 `make_result.py finalize --answers '{"status":"refused","status_reason":"encrypted PDF requires password"}'` | `status: "refused"`, `case_status: "blocked"` |
| **扫描版 / 无文字层页面** | `quality.json` 含 `unreadable_page`，生成 `flagged_pages/page_N.png` | 有 `tesseract` 自动 OCR；若仅部分页缺字则跳过纯图页并记入 `uncertainty[]`；若**全篇 0 块（`rc=4`）**，勿跑 `verify_nanopub.py`，直接 `finalize --answers '{"status":"undeterminable","status_reason":"scanned PDF without text layer"}'` | `parse_status: "partial"` 或 `status: "undeterminable"` |
| **证据跨图表（图片内数值）** | 正文仅提趋势，具体数字在图片中 | 仅抽取正文有文字支撑的定性断言，标 `evidence_type: "figure_or_table_observation"` + `confidence: "medium"` | 未文本化数值记入 `uncertainty[]` |
| **断言找不到支撑或冲突** | `quote_mismatch` / `polarity_conflict` | 用 `search` 重查；无支撑则剔除，原文前后矛盾则保留双方锚点并写入 `conflicts[]` | 严禁删改引文硬凑通过 |
| **预算逼近上限（>50 请求 / >720s）** | 轮次或耗时临近上限 | 立即停止扩展新章节，对已核实断言跑 `verify_nanopub.py` 与 `finalize` | 如实写清已覆盖章节范围 |

---

## 参考资源索引
- 受控关系词表：`references/controlled_vocabulary.json`
- 字段字典与拆解规范：`references/field_dictionary.md`
- 方法原理与边界：`references/method.md`
- 异常处置详情：`references/failure_modes.md`
- 本地实测与可复算 A/B 基准：`references/benchmark_results.md`（运行 `python3 scripts/benchmark_compare.py --ab-eval`）
- 多论文端到端实测与已知边界：`references/real_validation.md`
- 真实双 Agent 公平 A/B 对照报告：`references/real_ab.md`
- 20 条标准断言样例集：`examples/sample_20_assertions.json`
- 完整 `result.json` 输出样例：`examples/result.example.json`
- 最小调用示例：`examples/minimal_example.md`
