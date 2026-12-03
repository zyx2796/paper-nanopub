# 最小调用示例（示意输出，非正式案例结果）

> **声明**：以下输入、命令与输出均为**虚构的最小示意示例**，仅用于演示接口与完整调用流程，不代表平台任何正式测试案例或成绩。

## 1. 示意输入（`/input/case.json`）

```json
{
  "case_id": "demo-nanopub-001",
  "input_file": "/input/demo_paper.md",
  "output_contract": {"nanopubs": "list", "provenance": "dict", "nquads": "str", "qa": "dict"}
}
```

## 2. 调用命令

```bash
FOUND_SCRIPT=$(find /skills /app -maxdepth 4 -name 'ingest_source.py' 2>/dev/null | head -n 1)
export SKILL_DIR="${FOUND_SCRIPT:+$(cd "$(dirname "$FOUND_SCRIPT")/.." && pwd)}"
export SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"

python3 "$SKILL_DIR/scripts/ingest_source.py" inspect --input-dir /input --out /app/work/case_brief.json
python3 "$SKILL_DIR/scripts/make_result.py" init --case /input/case.json --out /app/output/result.json
python3 "$SKILL_DIR/scripts/ingest_source.py" parse /input/demo_paper.md --out /app/work/source
python3 "$SKILL_DIR/scripts/ingest_source.py" section /app/work/source/source.json --name "Results" --max-chars 8000
# (Agent drafts /app/work/nanopubs_raw.json; see examples/sample_20_assertions.json)
python3 "$SKILL_DIR/scripts/verify_nanopub.py" /app/work/source/source.json /app/work/nanopubs_raw.json --out /app/work/qa_report.json --strict
python3 "$SKILL_DIR/scripts/make_result.py" finalize --case /input/case.json --source /app/work/source/source.json --nanopubs /app/work/nanopubs_raw.json --qa /app/work/qa_report.json --out /app/output/result.json
python3 "$SKILL_DIR/scripts/make_result.py" validate --case /input/case.json --result /app/output/result.json
```

## 3. 示意输出（`nanopubs.nq` 节选，非正式案例结果）

```nquads
<https://purl.org/nanopub/temp/demo/NP001> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> <http://www.nanopub.org/nschema#Nanopublication> <https://purl.org/nanopub/temp/demo/NP001#Head> .
<https://example.org/entity/ILC3_activation> <http://purl.obolibrary.org/obo/RO_0002212> <https://example.org/entity/colitis_score> <https://purl.org/nanopub/temp/demo/NP001#assertion> .
<https://purl.org/nanopub/temp/demo/NP001#assertion> <http://purl.org/pav/derivedFrom> "p1-b4@p.1 :: ILC3 activation reduced colitis score by 42.5%." <https://purl.org/nanopub/temp/demo/NP001#provenance> .
```
