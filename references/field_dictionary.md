# 字段字典、拆解判据与 4-Graph Nanopublication 规范

## 1. 标准 Nanopublication 四图结构（`nanopubs.json`、`nanopubs.trig` 与 `nanopubs.nq`）

每条 Nanopublication 均包含四个严格解耦的命名子图（`head` / `assertion` / `provenance` / `pubinfo`）：

| 子图 | 必填字段 | 说明 |
|-|-|-|
| `head` | `graph`, `assertion`, `provenance`, `pubinfo` | 声明 `np:Nanopublication` 类型及四图关联 URI |
| `assertion` | `statement`, `subject`, `predicate`, `predicate_uri`, `object`, `polarity`, `conditions`, `confidence`, `confidence_rationale` | **原子可判真断言**：单句可独立判真（建议 ≤260 字，>480 字或 ≥3 句硬拦截）；关系词映射到 `controlled_vocabulary.json` 的 RO/SIO URI |
| `provenance` | `source` (`title`, `authors`, `year`, `doi`, `source_file`, `source_sha256_16`), `evidence[]` (`anchor`, `page`, `section`, `evidence_type`, `quote`) | 绑定**最小充分证据五元组**与原文物理定位，区分 `direct_evidence`、`quantitative_measurement`、`indirect_inference` 与 `negative_or_null_observation` |
| `pubinfo` | `created_at`, `creator`, `case_id` | 生成时间戳、`weekly-skill/nanopub-5.0.0` 版本标识与任务 ID |

## 2. 断言粒度判据（Atomic Granularity）

- **合格**：`"CircKcnt2 knockout increases ILC3 activation by 2.3-fold in DSS-induced colitis mice."`（单一主体、单一受控关系 `increases`、明确条件 `DSS-induced colitis mice`、可独立判真）
- **禁止（会被 `verify_nanopub.py` 拦截 `assertion_too_broad`）**：
  1. 把整段摘要或结果段落直接塞进 `statement`（>480 字符）；
  2. 单条 `statement` 内包含 3 个及以上完整句子；
  3. 用多个分号拼装互相独立的多条结论（须拆成 `NP001`, `NP002`, ...）。

## 3. 两级确定性核验（硬错误拦截 vs 韧性提醒）

1. **一级硬错误（`errors[]`，阻断 `all_passed`）**：
   - 结构与定位：假锚点（`missing_anchor`）、错页码（`page_mismatch`）、非逐字改写引文（`quote_mismatch`）、整段或多句拼接（`assertion_too_broad`，含 `ILC3.` 等标识符句末切分）、残留 `TODO`/`TBD`（`placeholder_found`）；
   - 事实与语义保真：篡改引文或编造断言数值（`number_unsupported` / `assertion_number_unsupported`，支持数词归一化并豁免 `C57BL/6`、`293T`、`Rag1-/-` 等标识符）、主客体未在引文落地（`entity_ungrounded`，支持词干与多词缩写匹配）、主动/被动语态关系方向反转（`direction_mismatch`）、从句级极性冲突（`polarity_conflict`，精确切分 `while/whereas` 对比从句）。
2. **二级韧性提醒（默认归入 `warnings[]` 不阻断执行；传 `--pedantic` 可升级为硬拦截）**：跨学科专业谓词自动归一化至 `SIO_000001`（`uncontrolled_predicate`）、重复断言由 `make_result.py` 自动合并（`duplicate_assertion`）、双从句提醒（260–480 字）与超长引文最小性提醒（`evidence_not_minimal`）。

## 4. 自动去重与多源证据归并规则

`make_result.py` 以归一化五元组 `(norm(subject), canonical_predicate, norm(object), polarity, norm(conditions))` 作为确定性去重键：同一论文在 Abstract 与 Results 重复表述的相同断言（即使一个用 `reduces`、一个用 `decreases`），自动合并为单条 Nanopublication，合并挂载所有不重复 `evidence[]` 锚点，并在 `dedup_log` 中完整留痕。
