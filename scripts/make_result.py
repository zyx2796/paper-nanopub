#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_result.py - auto-deduplicate & merge redundant assertions, serialize standard
4-Graph Nanopublication JSON-LD (nanopubs.json), W3C TriG (nanopubs.trig), W3C N-Quads
(nanopubs.nq), rich Markdown report (nanopubs.md), and contract-adaptive /app/output/result.json.

Subcommands:
    init     --case CASE_JSON --out RESULT_JSON
    finalize --case CASE_JSON --source SOURCE_JSON --nanopubs NANOPUBS_JSON --out RESULT_JSON
             [--vocab VOCAB_JSON] [--qa QA_JSON] [--answers ANSWERS_JSON] [--out-dir OUTPUT_DIR]
    validate --case CASE_JSON --result RESULT_JSON
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from collections import Counter

VALID_STATUSES = {"success", "partial", "undeterminable", "refused", "failed"}
PLACEHOLDER_RE = re.compile(r"\b(TODO|TBD|FIXME|PLACEHOLDER|INSERT_HERE)\b", re.I)
DEFAULT_VOCAB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references", "controlled_vocabulary.json")


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_json_or_inline(val: str | None, default):
    if not val:
        return default
    s = val.strip()
    if s.startswith(("{", "[")):
        try:
            return json.loads(s)
        except Exception:
            pass
    if os.path.exists(val):
        return load_json(val)
    return default


def save_json(path: str, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def extract_contract_keys(case: dict) -> list[str]:
    oc = case.get("output_contract")
    if oc is None:
        return []
    if isinstance(oc, list):
        out = []
        for it in oc:
            if isinstance(it, str):
                out.append(it)
            elif isinstance(it, dict) and (it.get("name") or it.get("field") or it.get("key")):
                out.append(str(it.get("name") or it.get("field") or it.get("key")))
        return out
    if isinstance(oc, dict):
        if isinstance(oc.get("properties"), dict):
            return list(oc["properties"].keys())
        if isinstance(oc.get("required_fields"), list):
            return [str(x) for x in oc["required_fields"]]
        if isinstance(oc.get("fields"), list):
            return extract_contract_keys({"output_contract": oc["fields"]})
        if isinstance(oc.get("fields"), dict):
            return list(oc["fields"].keys())
        meta = {"schema", "description", "version", "format"}
        return [k for k in oc.keys() if k not in meta]
    return []


def extract_contract_types(case: dict) -> dict[str, str]:
    oc = case.get("output_contract")
    types: dict[str, str] = {}
    if isinstance(oc, list):
        for it in oc:
            if isinstance(it, dict):
                k = it.get("name") or it.get("field") or it.get("key")
                t = it.get("type") or it.get("kind")
                if k and isinstance(t, str):
                    types[str(k)] = t.lower()
    elif isinstance(oc, dict):
        props = oc.get("properties") or (oc.get("fields") if isinstance(oc.get("fields"), dict) else None)
        if isinstance(props, dict):
            for k, v in props.items():
                if isinstance(v, dict) and isinstance(v.get("type"), str):
                    types[str(k)] = v["type"].lower()
                elif isinstance(v, str):
                    types[str(k)] = v.lower()
        elif isinstance(oc.get("fields"), list):
            return extract_contract_types({"output_contract": oc["fields"]})
        else:
            for k, v in oc.items():
                if isinstance(v, str):
                    types[str(k)] = v.lower()
                elif isinstance(v, dict) and isinstance(v.get("type"), str):
                    types[str(k)] = v["type"].lower()
    return types


def coerce_contract_type(val, typ: str):
    if typ in ("array", "list"):
        if isinstance(val, list):
            return val
        if isinstance(val, dict):
            merged = []
            for v in val.values():
                if isinstance(v, list):
                    merged.extend(v)
                elif v not in (None, ""):
                    merged.append(v)
            return merged
        return [val] if val not in (None, "") else []
    if typ in ("object", "dict"):
        return val if isinstance(val, dict) else {"value": val}
    if typ in ("string", "str"):
        return val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
    return val


def case_id_of(case: dict) -> str:
    return str(case.get("case_id") or case.get("id") or "unknown_case")


def base_skeleton(case: dict) -> dict:
    res = {
        "case_id": case_id_of(case),
        "status": "partial",
        "status_reason": "initialized partial skeleton before nanopublication extraction completes",
        "sources": [],
        "evidence": [],
        "uncertainty": [],
        "not_reported": [],
        "conflicts": [],
        "artifacts": {},
        "qa_summary": {},
        "change_log": [],
    }
    for k in extract_contract_keys(case):
        res.setdefault(k, None)
    return res


def slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", (s or "").strip()).strip("_") or "entity"


def nq_escape(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "")


def dedup_and_merge_items(items: list[dict], syn_to_canon: dict) -> tuple[list[dict], list[dict]]:
    """Merge duplicate normalized (subject, predicate, object, polarity, conditions), combining evidence."""
    merged = []
    index_by_key = {}
    dedup_log = []
    for raw in items:
        asrt = raw.get("assertion") if isinstance(raw.get("assertion"), dict) else raw
        subj = (asrt.get("subject") or "").strip()
        pred_raw = (asrt.get("predicate") or "").strip()
        pslug = re.sub(r"[^a-z0-9_]+", "_", pred_raw.lower()).strip("_")
        canon = syn_to_canon.get(pslug) or syn_to_canon.get(pred_raw.lower()) or pslug
        obj = (asrt.get("object") or "").strip()
        pol = norm(asrt.get("polarity") or "positive")
        cond = norm(asrt.get("conditions") or "")
        key = (norm(subj), canon, norm(obj), pol, cond)
        evs = list(raw.get("evidence") or asrt.get("evidence") or [])
        if key in index_by_key:
            target = merged[index_by_key[key]]
            existing_ancs = {(e.get("anchor"), e.get("quote")) for e in target["_evs"]}
            added = 0
            for e in evs:
                if (e.get("anchor"), e.get("quote")) not in existing_ancs:
                    target["_evs"].append(e)
                    existing_ancs.add((e.get("anchor"), e.get("quote")))
                    added += 1
            dedup_log.append({
                "merged_from": raw.get("np_id"),
                "into": target.get("np_id"),
                "triple": f"{subj} | {canon} | {obj}",
                "added_evidence_count": added,
            })
        else:
            copy_item = dict(raw)
            copy_item["_evs"] = evs
            copy_item["_canon_pred"] = canon
            index_by_key[key] = len(merged)
            merged.append(copy_item)
    return merged, dedup_log


def build_nanopub_graphs(payload: dict, source: dict, vocab: dict, case_id: str) -> tuple[dict, str, str]:
    """Build 4-Graph JSON-LD + W3C N-Quads (.nq) + W3C TriG (.trig) serializations."""
    src_by_anc = {b["anchor"]: b for b in source.get("blocks", [])}
    prov_meta = dict(source.get("meta", {}).get("provenance") or {})
    if isinstance(payload.get("provenance"), dict):
        for k, v in payload["provenance"].items():
            if v is not None and v != "" and v != []:
                prov_meta[k] = v

    preds = vocab.get("predicates") or {}
    fallback_uri = (vocab.get("fallback_predicate") or {}).get("uri", "http://semanticscience.org/resource/SIO_000001")
    syn_to_canon = {}
    for c, info in preds.items():
        syn_to_canon[c.lower()] = c
        for sy in (info.get("synonyms") or []):
            syn_to_canon[sy.lower()] = c

    raw_items = payload.get("nanopubs") or payload.get("assertions") or []
    items, dedup_log = dedup_and_merge_items(raw_items, syn_to_canon)

    ts = utc_now()
    graphs, nq_lines, trig_blocks = [], [], [
        "@prefix np: <http://www.nanopub.org/nschema#> .",
        "@prefix prov: <http://www.w3.org/ns/prov#> .",
        "@prefix pav: <http://purl.org/pav/> .",
        "@prefix dcterms: <http://purl.org/dc/terms/> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
        "",
    ]
    sha_prefix = (prov_meta.get("source_sha256_16") or hashlib.sha256(case_id.encode()).hexdigest()[:12])[:12]
    doi_uri = f"https://doi.org/{prov_meta['doi']}" if prov_meta.get("doi") else f"urn:source:{sha_prefix}"

    pol_counts, evtype_counts = Counter(), Counter()
    used_ids = set()

    for idx, item in enumerate(items, 1):
        raw_id = str(item.get("np_id") or "").strip()
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-]{0,23}", raw_id) and raw_id not in used_ids:
            np_id = raw_id
        else:
            np_id = f"NP{idx:03d}"
            while np_id in used_ids:
                idx += 1
                np_id = f"NP{idx:03d}"
        used_ids.add(np_id)
        asrt = item.get("assertion") if isinstance(item.get("assertion"), dict) else item
        canon = item["_canon_pred"]
        pred_uri = (preds.get(canon) or {}).get("uri") or fallback_uri
        pol = asrt.get("polarity") or "positive"
        pol_counts[pol] += 1

        base_uri = f"https://purl.org/nanopub/temp/{sha_prefix}/{np_id}"
        g_head, g_asrt, g_prov, g_pub = f"{base_uri}#Head", f"{base_uri}#assertion", f"{base_uri}#provenance", f"{base_uri}#pubinfo"
        subj_uri = f"https://example.org/entity/{slug(asrt.get('subject', ''))}"
        obj_uri = f"https://example.org/entity/{slug(asrt.get('object', ''))}"

        evs = []
        for e in item["_evs"]:
            ec = dict(e)
            anc = ec.get("anchor")
            if anc in src_by_anc:
                if not ec.get("section"):
                    ec["section"] = src_by_anc[anc].get("section")
                if ec.get("bbox") is None and src_by_anc[anc].get("bbox") is not None:
                    ec["bbox"] = src_by_anc[anc]["bbox"]
            ev_t = ec.get("evidence_type") or "direct_evidence"
            ec["evidence_type"] = ev_t
            evtype_counts[ev_t] += 1
            evs.append(ec)

        conf = item.get("confidence") or asrt.get("confidence") or "high"
        conf_rat = (item.get("confidence_rationale") or asrt.get("confidence_rationale")
                    or f"Supported by {len(evs)} verbatim block-anchored evidence span(s) ({evs[0]['evidence_type'] if evs else 'direct_evidence'})")

        np_obj = {
            "@id": base_uri,
            "@type": "np:Nanopublication",
            "np_id": np_id,
            "uri": base_uri,
            "head": {
                "@id": g_head, "@type": "np:Head", "graph": g_head,
                "np:hasAssertion": {"@id": g_asrt}, "np:hasProvenance": {"@id": g_prov}, "np:hasPublicationInfo": {"@id": g_pub},
                "assertion": g_asrt, "provenance": g_prov, "pubinfo": g_pub,
            },
            "assertion": {
                "@id": g_asrt, "@type": "np:Assertion", "graph": g_asrt,
                "@graph": [
                    {"@id": subj_uri, "rdfs:label": asrt.get("subject"), pred_uri: {"@id": obj_uri}},
                    {"@id": obj_uri, "rdfs:label": asrt.get("object")},
                ],
                "statement": asrt.get("statement") or asrt.get("claim"),
                "subject": asrt.get("subject"),
                "predicate": canon,
                "predicate_uri": pred_uri,
                "object": asrt.get("object"),
                "polarity": pol,
                "conditions": asrt.get("conditions"),
                "confidence": conf,
                "confidence_rationale": conf_rat,
            },
            "provenance": {
                "@id": g_prov, "@type": "np:Provenance", "graph": g_prov,
                "prov:wasDerivedFrom": {"@id": doi_uri},
                "source": prov_meta, "source_uri": doi_uri, "evidence": evs,
            },
            "pubinfo": {
                "@id": g_pub, "@type": "np:PublicationInfo", "graph": g_pub,
                "dcterms:created": ts, "created_at": ts,
                "creator": "weekly-skill/nanopub-5.0.0", "case_id": case_id,
            },
        }
        graphs.append(np_obj)

        # N-Quads
        stmt_esc = nq_escape(asrt.get("statement") or asrt.get("claim") or "")
        nq_lines.extend([
            f'<{base_uri}> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> <http://www.nanopub.org/nschema#Nanopublication> <{g_head}> .',
            f'<{base_uri}> <http://www.nanopub.org/nschema#hasAssertion> <{g_asrt}> <{g_head}> .',
            f'<{base_uri}> <http://www.nanopub.org/nschema#hasProvenance> <{g_prov}> <{g_head}> .',
            f'<{base_uri}> <http://www.nanopub.org/nschema#hasPublicationInfo> <{g_pub}> <{g_head}> .',
            f'<{subj_uri}> <{pred_uri}> <{obj_uri}> <{g_asrt}> .',
            f'<{subj_uri}> <http://www.w3.org/2000/01/rdf-schema#label> "{nq_escape(asrt.get("subject", ""))}" <{g_asrt}> .',
            f'<{obj_uri}> <http://www.w3.org/2000/01/rdf-schema#label> "{nq_escape(asrt.get("object", ""))}" <{g_asrt}> .',
            f'<{g_asrt}> <http://purl.org/dc/terms/description> "{stmt_esc}" <{g_asrt}> .',
            f'<{g_asrt}> <http://www.w3.org/ns/prov#wasDerivedFrom> <{doi_uri}> <{g_prov}> .',
        ])
        ev_trig_lines = []
        for ev in evs:
            ev_loc = f"{ev.get('anchor', '')}@p.{ev.get('page', '')}"
            ev_lit = f"{nq_escape(ev_loc)} :: {nq_escape(ev.get('quote', ''))}"
            nq_lines.append(f'<{g_asrt}> <http://purl.org/pav/derivedFrom> "{ev_lit}" <{g_prov}> .')
            ev_trig_lines.append(f'    <{g_asrt}> pav:derivedFrom "{ev_lit}" .')
        nq_lines.append(f'<{base_uri}> <http://purl.org/dc/terms/created> "{ts}"^^<http://www.w3.org/2001/XMLSchema#dateTime> <{g_pub}> .')

        # TriG 4-named-graph block
        trig_blocks.extend([
            f"<{g_head}> {{",
            f"    <{base_uri}> a np:Nanopublication ;",
            f"        np:hasAssertion <{g_asrt}> ;",
            f"        np:hasProvenance <{g_prov}> ;",
            f"        np:hasPublicationInfo <{g_pub}> .",
            "}",
            f"<{g_asrt}> {{",
            f"    <{subj_uri}> <{pred_uri}> <{obj_uri}> ; rdfs:label \"{nq_escape(asrt.get('subject', ''))}\" .",
            f"    <{obj_uri}> rdfs:label \"{nq_escape(asrt.get('object', ''))}\" .",
            f"    <{g_asrt}> dcterms:description \"{stmt_esc}\" .",
            "}",
            f"<{g_prov}> {{",
            f"    <{g_asrt}> prov:wasDerivedFrom <{doi_uri}> .",
            *ev_trig_lines,
            "}",
            f"<{g_pub}> {{",
            f"    <{base_uri}> dcterms:created \"{ts}\"^^xsd:dateTime .",
            "}",
            "",
        ])

    stats = {
        "total_nanopubs": len(graphs),
        "deduplicated_merged_count": len(dedup_log),
        "polarity_distribution": dict(pol_counts),
        "evidence_type_distribution": dict(evtype_counts),
        "total_evidence_anchors": sum(len(g["provenance"]["evidence"]) for g in graphs),
    }

    jsonld_named_graphs = []
    for g in graphs:
        ev_lits = [f"{e.get('anchor', '')}@p.{e.get('page', '')} :: {e.get('quote', '')}"
                   for e in g["provenance"]["evidence"]]
        jsonld_named_graphs.extend([
            {
                "@id": g["head"]["@id"],
                "@graph": [{
                    "@id": g["@id"], "@type": "np:Nanopublication",
                    "np:hasAssertion": {"@id": g["assertion"]["@id"]},
                    "np:hasProvenance": {"@id": g["provenance"]["@id"]},
                    "np:hasPublicationInfo": {"@id": g["pubinfo"]["@id"]},
                }],
            },
            {
                "@id": g["assertion"]["@id"],
                "@graph": [
                    *g["assertion"]["@graph"],
                    {"@id": g["assertion"]["@id"], "dcterms:description": g["assertion"]["statement"] or ""},
                ],
            },
            {
                "@id": g["provenance"]["@id"],
                "@graph": [{
                    "@id": g["assertion"]["@id"],
                    "prov:wasDerivedFrom": g["provenance"]["prov:wasDerivedFrom"],
                    **({"pav:derivedFrom": ev_lits} if ev_lits else {}),
                }],
            },
            {
                "@id": g["pubinfo"]["@id"],
                "@graph": [{
                    "@id": g["@id"],
                    "dcterms:created": {"@value": g["pubinfo"]["dcterms:created"], "@type": "xsd:dateTime"},
                }],
            },
        ])

    out_json = {
        "@context": {
            "np": "http://www.nanopub.org/nschema#",
            "prov": "http://www.w3.org/ns/prov#",
            "pav": "http://purl.org/pav/",
            "dcterms": "http://purl.org/dc/terms/",
            "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
            "xsd": "http://www.w3.org/2001/XMLSchema#",
        },
        "@graph": jsonld_named_graphs,
        "schema": "weekly-skill.nanopubs/4",
        "case_id": case_id,
        "provenance": prov_meta,
        "summary_stats": stats,
        "dedup_log": dedup_log,
        "count": len(graphs),
        "nanopubs": graphs,
    }
    return out_json, "\n".join(nq_lines) + ("\n" if nq_lines else ""), "\n".join(trig_blocks)


def render_nanopubs_md(np_doc: dict, payload: dict) -> str:
    prov = np_doc.get("provenance") or {}
    st = np_doc.get("summary_stats") or {}
    lines = [
        "# Nanopublication 科研原子断言与证据溯源报告",
        "",
        "## 1. 来源文献元数据（Source Provenance）",
        "",
        f"- **文献标题**：{prov.get('title') or '*未报告 (not_reported)*'}",
        f"- **作者列表**：{', '.join(prov['authors']) if isinstance(prov.get('authors'), list) else (prov.get('authors') or '*未报告 (not_reported)*')}",
        f"- **发表年份**：{prov.get('year') or '*未报告*'} {('(' + prov['year_source'] + ')') if prov.get('year_source') else ''}",
        f"- **DOI / 唯一标识**：{prov.get('doi') or '*未报告*'} (源文件: `{prov.get('source_file', '')}`, SHA256-16: `{prov.get('source_sha256_16', '')}`)",
        "",
        "## 2. 拆解与对齐统计概览",
        "",
        f"- **原子 Nanopublication 总数**：**{st.get('total_nanopubs', 0)}** 条（自动去重归并冗余条目：{st.get('deduplicated_merged_count', 0)} 条）",
        f"- **绑定原文证据锚点总数**：**{st.get('total_evidence_anchors', 0)}** 处",
        f"- **极性分布**：`{json.dumps(st.get('polarity_distribution', {}), ensure_ascii=False)}`",
        f"- **证据类型分布**：`{json.dumps(st.get('evidence_type_distribution', {}), ensure_ascii=False)}`",
        "",
        "## 3. 原子断言总览表",
        "",
        "| ID | 主体 (Subject) | 受控关系 (Predicate) | 客体 (Object) | 极性 | 限定条件 / 范围 | 证据定位 | 置信度 |",
        "|-|-|-|-|-|-|-|",
    ]
    for np_item in np_doc.get("nanopubs", []):
        a = np_item["assertion"]
        evs = np_item["provenance"]["evidence"]
        locs = ", ".join(f"`{e.get('anchor')}`(p.{e.get('page')})" for e in evs)
        lines.append(
            f"| `{np_item['np_id']}` | {str(a.get('subject','')).replace('|','\\|')} | `{a.get('predicate','')}` | "
            f"{str(a.get('object','')).replace('|','\\|')} | {a.get('polarity','positive')} | "
            f"{str(a.get('conditions') or '—').replace('|','\\|')} | {locs} | {a.get('confidence','high')} |"
        )

    lines.extend(["", "## 4. 逐条断言、最小充分证据与置信度依据详情", ""])
    for np_item in np_doc.get("nanopubs", []):
        a = np_item["assertion"]
        evs = np_item["provenance"]["evidence"]
        lines.extend([
            f"### {np_item['np_id']} — {a.get('statement')}",
            f"- **标识符 URI**：`{np_item['uri']}`",
            f"- **三元组**：`{a.get('subject')}` —[`{a.get('predicate')}` (<{a.get('predicate_uri')}>)]→ `{a.get('object')}`",
            f"- **限定条件与极性**：条件 = `{a.get('conditions') or '通用/原文默认背景'}` ｜ 极性 = `{a.get('polarity')}`",
            f"- **置信度与依据**：**{a.get('confidence')}** — {a.get('confidence_rationale')}",
            "- **绑定原文最小充分证据**：",
        ])
        for e in evs:
            sec_str = f", 章节: {e['section']}" if e.get("section") else ""
            lines.append(f"  - `{e.get('anchor')}`（第 {e.get('page')} 页{sec_str}，类型：`{e.get('evidence_type')}`）：*“{e.get('quote')}”*")
        lines.append("")

    if np_doc.get("dedup_log"):
        lines.extend(["## 5. 去重与证据合并记录（Deduplication Log）", ""])
        for d in np_doc["dedup_log"]:
            lines.append(f"- 将重复条目 `{d['merged_from']}` 归并至 `{d['into']}`（`{d['triple']}`，新增合并证据 {d['added_evidence_count']} 处）")
        lines.append("")

    if payload.get("dropped_log"):
        lines.extend(["## 5b. 语义复核剔除记录（Semantic Review Dropped）", ""])
        for d in payload["dropped_log"]:
            lines.append(f"- 已剔除 `{d['np_id']}`（`{d.get('code', 'semantic')}`）：{d.get('basis', '')}")
        lines.append("")

    if payload.get("not_reported") or payload.get("uncertainty") or payload.get("conflicts"):
        lines.extend(["## 6. 未报告、不确定性与冲突说明", ""])
        for x in (payload.get("not_reported") or []):
            lines.append(f"- **[未报告 / not_reported]** {x}")
        for x in (payload.get("uncertainty") or []):
            lines.append(f"- **[待人工确认 / uncertainty]** {x}")
        for x in (payload.get("conflicts") or []):
            lines.append(f"- **[材料冲突 / conflict]** {x}")
        lines.append("")
    return "\n".join(lines) + "\n"


def cmd_init(case_path: str, out_path: str):
    case = load_json(case_path)
    sk = base_skeleton(case)
    sk["change_log"].append({"at": utc_now(), "action": "init", "detail": "wrote partial result.json skeleton"})
    save_json(out_path, sk)
    print(json.dumps({"action": "init", "out": os.path.abspath(out_path), "case_id": sk["case_id"],
                      "contract_keys": extract_contract_keys(case)}, ensure_ascii=False, indent=2))
    return 0


def cmd_finalize(a):
    case = load_json(a.case)
    source = load_json(a.source) if a.source and os.path.exists(a.source) else {}
    payload = load_json_or_inline(a.nanopubs, {"nanopubs": []})
    vocab = load_json(a.vocab) if a.vocab and os.path.exists(a.vocab) else {}
    qa = load_json(a.qa) if a.qa and os.path.exists(a.qa) else None
    ans = load_json_or_inline(a.answers, {})
    if not isinstance(ans, dict):
        ans = {}

    prev = load_json(a.out) if os.path.exists(a.out) else base_skeleton(case)
    res = base_skeleton(case)
    if isinstance(prev.get("change_log"), list):
        res["change_log"] = list(prev["change_log"])

    out_dir = a.out_dir or os.path.dirname(os.path.abspath(a.out))
    os.makedirs(out_dir, exist_ok=True)

    # Load optional semantic_review[] before building graphs so decision=='drop' removes invalid assertions
    sem_rev_arg = getattr(a, "semantic_review", None)
    nanopub_dir = os.path.dirname(os.path.abspath(a.nanopubs)) if (a.nanopubs and not a.nanopubs.strip().startswith(("{", "["))) else out_dir
    sem_rev_path = sem_rev_arg or os.path.join(nanopub_dir, "semantic_review.json")
    sem_review = []
    if sem_rev_arg and sem_rev_arg.strip().startswith(("[", "{")):
        sr_raw = load_json_or_inline(sem_rev_arg, [])
        sem_review = sr_raw.get("semantic_review", sr_raw) if isinstance(sr_raw, dict) else (sr_raw if isinstance(sr_raw, list) else [])
    elif sem_rev_path and os.path.exists(sem_rev_path):
        sr_raw = load_json(sem_rev_path)
        sem_review = sr_raw.get("semantic_review", sr_raw) if isinstance(sr_raw, dict) else (sr_raw if isinstance(sr_raw, list) else [])
    elif isinstance(ans, dict) and isinstance(ans.get("semantic_review"), list):
        sem_review = ans["semantic_review"]
    elif isinstance(payload.get("semantic_review"), list):
        sem_review = payload["semantic_review"]

    SEM_WARN_CODES = {"entity_ungrounded", "direction_mismatch", "polarity_conflict", "assertion_number_unsupported"}
    qa_warnings = (qa.get("warnings") or []) if qa else []
    qa_warn_pairs = {(w.get("code"), w.get("np_id")) for w in qa_warnings}
    qa_warn_ids = {w.get("np_id") for w in qa_warnings if w.get("np_id")}

    def _valid_basis(b) -> bool:
        s = str(b or "").strip()
        min_l = 6 if re.search(r"[\u4e00-\u9fff]", s) else 10
        return len(s) >= min_l

    valid_reviews = [
        r for r in sem_review
        if isinstance(r, dict)
        and r.get("decision") in ("accept", "fix", "drop")
        and _valid_basis(r.get("basis"))
    ]
    drop_by_id = {}
    invalid_drops = []
    for r in valid_reviews:
        if r.get("decision") == "drop" and r.get("np_id"):
            rid, rcode = str(r["np_id"]), r.get("code")
            if (rcode and (rcode, rid) in qa_warn_pairs) or (not rcode and rid in qa_warn_ids):
                drop_by_id[rid] = r
            else:
                invalid_drops.append(f"invalid_drop ignored for {rid} ({rcode or 'no_code'}): not flagged in qa.warnings[]")
    dropped_log = []
    if drop_by_id:
        kept_items = []
        for idx_r, raw_it in enumerate(payload.get("nanopubs") or payload.get("assertions") or [], 1):
            rid = str(raw_it.get("np_id") or f"NP{idx_r:03d}").strip()
            if rid in drop_by_id:
                r = drop_by_id[rid]
                dropped_log.append({"np_id": rid, "code": r.get("code"), "basis": r.get("basis")})
            else:
                kept_items.append(raw_it)
        payload = dict(payload)
        payload["nanopubs"] = kept_items
        payload["dropped_log"] = dropped_log

    np_doc, nq_text, trig_text = build_nanopub_graphs(payload, source, vocab, case_id_of(case))
    np_md = render_nanopubs_md(np_doc, payload)
    save_json(os.path.join(out_dir, "nanopubs.json"), np_doc)
    with open(os.path.join(out_dir, "nanopubs.nq"), "w", encoding="utf-8") as f:
        f.write(nq_text)
    with open(os.path.join(out_dir, "nanopubs.trig"), "w", encoding="utf-8") as f:
        f.write(trig_text)
    with open(os.path.join(out_dir, "nanopubs.md"), "w", encoding="utf-8") as f:
        f.write(np_md)
    with open(os.path.join(out_dir, "assertions.jsonl"), "w", encoding="utf-8") as f:
        for g in np_doc["nanopubs"]:
            f.write(json.dumps({
                "np_id": g["np_id"], "uri": g["uri"],
                "assertion": g["assertion"], "evidence": g["provenance"]["evidence"],
                "provenance": g["provenance"]["source"],
            }, ensure_ascii=False) + "\n")
    if qa:
        save_json(os.path.join(out_dir, "qa_report.json"), qa)

    # Build 5-tuple evidence_map (file + sha256 + page + anchor + quote) & explicit 8-check verification table
    prov_src_file = np_doc["provenance"].get("source_file") or os.path.basename(source.get("meta", {}).get("source", ""))
    prov_sha = np_doc["provenance"].get("source_sha256_16") or ""
    evidence_map = {}
    flat_evs = []
    for np_item in np_doc["nanopubs"]:
        mapped_evs = []
        for e in np_item["provenance"]["evidence"]:
            item_ev = {
                "np_id": np_item["np_id"],
                "source_file": prov_src_file,
                "sha256": prov_sha,
                "source_sha256_16": prov_sha,
                "page": e.get("page"),
                "anchor": e.get("anchor"),
                **({"bbox": e["bbox"]} if e.get("bbox") is not None else {}),
                "section": e.get("section"),
                "evidence_type": e.get("evidence_type"),
                "quote": e.get("quote"),
            }
            mapped_evs.append(item_ev)
            flat_evs.append(item_ev)
        evidence_map[np_item["np_id"]] = mapped_evs

    doc_struct = source.get("document_structure") or {
        "title": np_doc["provenance"].get("title"),
        "authors": np_doc["provenance"].get("authors"),
        "year": np_doc["provenance"].get("year"),
        "doi": np_doc["provenance"].get("doi"),
        "pages": source.get("meta", {}).get("pages"),
        "sections": source.get("sections", []),
        "captions": source.get("captions", []),
    }

    # Always include rich structured outputs directly on root of result.json
    res["parse_status"] = "partial" if source.get("quality", {}).get("warnings") else "ok"
    res["document_structure"] = doc_struct
    res["provenance"] = np_doc["provenance"]
    res["summary_stats"] = np_doc["summary_stats"]
    res["nanopublications"] = np_doc["nanopubs"]
    res["evidence_map"] = evidence_map
    if np_doc["dedup_log"]:
        res["dedup_log"] = np_doc["dedup_log"]

    for k, v in ans.items():
        res[k] = v
    res["case_id"] = case_id_of(case)
    if not res.get("evidence"):
        res["evidence"] = flat_evs

    # Sync provenance missing fields into not_reported honestly
    for nf in (np_doc["provenance"].get("not_reported_fields") or []):
        tag = f"provenance.{nf}"
        if tag not in (res.get("not_reported") or []) and nf not in (res.get("not_reported") or []):
            res.setdefault("not_reported", []).append(tag)

    for k in ("not_reported", "uncertainty", "conflicts"):
        if payload.get(k):
            res[k] = list(res.get(k) or []) + [x for x in payload[k] if x not in (res.get(k) or [])]
    if source.get("quality", {}).get("warnings"):
        for w in source["quality"]["warnings"]:
            res["uncertainty"].append({"source": "ingest_source", **w})

    src_name = prov_src_file
    if src_name and src_name not in res["sources"]:
        res["sources"].append(src_name)

    # Priority KEY_SEMANTICS runtime contract mapper (ordered specific -> general, zero-null guarantee)
    contract_keys = extract_contract_keys(case)
    for k in contract_keys:
        if res.get(k) is not None:
            continue
        lk = k.lower()
        if "provenance_and_change" in lk or ("change" in lk and "log" in lk):
            res[k] = {"provenance": np_doc["provenance"], "change_log": res["change_log"], "dedup_log": np_doc["dedup_log"]}
        elif "evidence_map" in lk or "page_evidence" in lk:
            res[k] = evidence_map
        elif any(w in lk for w in ("nanopub", "assertion", "claim", "finding", "conclusion", "knowledge_unit")):
            res[k] = np_doc["nanopubs"]
        elif "trig" in lk:
            res[k] = trig_text
        elif any(w in lk for w in ("nquad", "nq", "rdf")):
            res[k] = nq_text
        elif any(w in lk for w in ("graph", "triple", "node")):
            res[k] = np_doc["@graph"]
        elif any(w in lk for w in ("document_structure", "doc_structure", "outline", "section")):
            res[k] = doc_struct
        elif any(w in lk for w in ("provenance", "source_meta", "paper_meta", "citation", "bibliograph")):
            res[k] = np_doc["provenance"]
        elif any(w in lk for w in ("evidence", "anchor", "locator")):
            res[k] = flat_evs
        elif any(w in lk for w in ("uncertain", "limit", "open_question", "human_review", "unanswered")):
            res[k] = {"uncertainty": res["uncertainty"], "not_reported": res["not_reported"], "conflicts": res["conflicts"]}
        elif any(w in lk for w in ("stat", "metric", "coverage", "scope", "count")):
            res[k] = np_doc["summary_stats"]
        elif any(w in lk for w in ("qa_pair", "qa_list", "question")):
            res[k] = (
                ans.get(k) or ans.get("qa_pairs")
                or [
                    {
                        "np_id": g["np_id"],
                        "question": f"What is the verified relationship between {g['assertion']['subject']} and {g['assertion']['object']}?",
                        "answer": g["assertion"]["statement"],
                        "evidence": g["provenance"]["evidence"],
                    }
                    for g in np_doc["nanopubs"]
                ]
            )
        elif any(w in lk for w in ("qa", "verif", "quality", "check", "valid")):
            res[k] = qa or {"status": "not_run"}
        elif any(w in lk for w in ("deliverable", "report", "markdown", "note", "summary", "overview", "answer", "analysis", "text")):
            res[k] = np_md
        elif any(w in lk for w in ("export", "artifact", "file")):
            res[k] = ["nanopubs.json", "nanopubs.trig", "nanopubs.nq", "nanopubs.md"]
        elif any(w in lk for w in ("figure", "caption", "table")):
            res[k] = doc_struct.get("captions", [])
        else:
            # Structured non-null fallback if contract requests an unanticipated custom key not in answers.json
            res[k] = {
                "summary": f"{np_doc['count']} verified atomic nanopublications extracted from {src_name or 'source'}",
                "nanopublications_count": np_doc["count"],
                "provenance": np_doc["provenance"],
            }

    contract_types = extract_contract_types(case)
    for k in contract_keys:
        if k in contract_types and res.get(k) is not None:
            res[k] = coerce_contract_type(res[k], contract_types[k])

    if qa:
        res["qa_summary"] = {
            "all_passed": qa.get("all_passed"),
            "error_count": qa.get("error_count"),
            "warning_count": qa.get("warning_count"),
            "metrics": qa.get("metrics"),
        }

    if sem_review:
        res["semantic_review"] = sem_review
    if dropped_log:
        res["dropped_log"] = dropped_log
        for d in dropped_log:
            res["uncertainty"].append(f"dropped {d['np_id']} ({d.get('code')}): {d.get('basis')}")
    for inv_d in invalid_drops:
        res["uncertainty"].append(inv_d)

    sem_warns = [w for w in qa_warnings if w.get("code") in SEM_WARN_CODES]
    reviewed_pairs = {
        (r.get("code"), r.get("np_id"))
        for r in valid_reviews
    }
    reviewed_ids = {r.get("np_id") for r in valid_reviews if not r.get("code")}
    unadjudicated = [
        w for w in sem_warns
        if (w.get("code"), w.get("np_id")) not in reviewed_pairs and w.get("np_id") not in reviewed_ids
    ]

    explicit_status = ans.get("status") if isinstance(ans, dict) else None
    if explicit_status in VALID_STATUSES:
        res["status"] = explicit_status
        if ans.get("status_reason"):
            res["status_reason"] = ans["status_reason"]
    if qa is None:
        if explicit_status not in ("refused", "failed", "undeterminable"):
            res["status"] = "partial"
            res["status_reason"] = "nanopublications assembled without deterministic QA verification (--qa not provided)"
    elif not qa.get("all_passed"):
        res["status"] = "partial"
        res["status_reason"] = f"QA reported {qa.get('error_count')} unresolved hard error(s)"
    elif unadjudicated and explicit_status not in ("refused", "failed", "undeterminable"):
        res["status"] = "partial"
        flagged_tags = [f"{w.get('np_id')}:{w.get('code')}" for w in unadjudicated]
        res["status_reason"] = (
            f"{len(unadjudicated)} advisory semantic warning(s) not adjudicated in semantic_review[]: {', '.join(flagged_tags[:6])}"
        )
        for tag in flagged_tags:
            if tag not in res["uncertainty"]:
                res["uncertainty"].append(f"unadjudicated semantic warning ({tag})")
    elif np_doc["count"] == 0 and explicit_status not in ("refused", "failed", "undeterminable"):
        res["status"] = "partial"
        res["status_reason"] = "all assertions dropped after semantic_review adjudication"
    elif qa.get("all_passed"):
        if explicit_status not in ("refused", "failed", "undeterminable"):
            res["status"] = "success"
            n_unc = len(res.get("uncertainty") or [])
            rev_note = f"; {len(sem_review)} semantic warning(s) adjudicated in semantic_review[]" if sem_warns and sem_review else ""
            if n_unc:
                res["status_reason"] = (
                    f"{np_doc['count']} atomic nanopublication(s) verified ({qa['metrics']['evidence_verified']} anchors passed{rev_note}; "
                    f"{n_unc} declared uncertainty/caveat item(s))"
                )
            else:
                res["status_reason"] = f"{np_doc['count']} atomic nanopublication(s) verified ({qa['metrics']['evidence_verified']} anchors passed{rev_note})"
    elif res.get("status") not in VALID_STATUSES:
        res["status"] = "partial"

    all_contract_filled = all(res.get(k) is not None for k in contract_keys)
    qa_ok = bool(qa and qa.get("all_passed"))
    res["case_status"] = (
        "blocked" if res["status"] in ("refused", "failed", "undeterminable")
        else ("complete" if (res["status"] == "success" and all_contract_filled and qa_ok and not unadjudicated) else "incomplete")
    )
    err_codes = {e.get("code") for e in (qa.get("errors") or [])} if qa else set()
    warn_codes = {w.get("code") for w in qa_warnings}

    def tri(codes: set[str]) -> str:
        if np_doc["count"] == 0:
            return "n/a"
        if not qa:
            return "fail"
        if err_codes & codes:
            return "fail"
        if warn_codes & codes:
            return "warn"
        return "pass"

    five_tuple_ok = bool(flat_evs) and all(
        all(e.get(fld) not in (None, "") for fld in ("source_file", "sha256", "page", "anchor", "quote"))
        for e in flat_evs
    )
    src_warns = source.get("quality", {}).get("warnings") or []
    prov_not_rep = np_doc["provenance"].get("not_reported_fields") or []
    unc_synced = (len(res["uncertainty"]) >= len(src_warns)) and all(
        (f"provenance.{f}" in res["not_reported"] or f in res["not_reported"]) for f in prov_not_rep
    )

    checks = [
        {"check": "contract_keys_covered", "status": "pass" if all_contract_filled else "fail",
         "detail": f"{sum(1 for k in contract_keys if res.get(k) is not None)}/{len(contract_keys)} output_contract keys populated & type-coerced"},
        {"check": "atomic_granularity", "status": tri({"assertion_too_broad"}),
         "detail": f"{np_doc['count']} single-claim S-P-O assertions (atomic_pass_rate={qa['metrics']['atomic_pass_rate'] if qa else 0.0})"},
        {"check": "anchor_and_page_valid", "status": tri({"missing_anchor", "page_mismatch"}),
         "detail": f"{len(flat_evs)} block anchors verified against source.json"},
        {"check": "verbatim_quote_matched", "status": tri({"quote_mismatch", "missing_quote"}),
         "detail": "sliding-window verbatim quote check >= 0.85"},
        {"check": "numeric_fidelity", "status": tri({"number_unsupported", "assertion_number_unsupported"}),
         "detail": "quote & assertion numeric tokens checked against cited source block"},
        {"check": "semantic_entity_direction_polarity", "status": tri({"entity_ungrounded", "direction_mismatch", "polarity_conflict"}),
         "detail": (f"semantic_pass_rate={qa['metrics'].get('semantic_pass_rate', 0.0) if qa else 0.0}; "
                    f"{len(sem_warns)} advisory item(s), {len(unadjudicated)} unadjudicated")},
        {"check": "controlled_vocabulary_mapped", "status": ("n/a" if np_doc["count"] == 0 else tri({"uncontrolled_predicate"})),
         "detail": f"vocab_mapped_rate={qa['metrics'].get('vocab_mapped_rate', 0.0) if qa else 0.0}; long-tail predicates normalized to SIO_000001"},
        {"check": "dedup_and_provenance_five_tuple", "status": ("n/a" if np_doc["count"] == 0 else ("pass" if five_tuple_ok else "fail")),
         "detail": f"5-tuple (source_file+sha256+page+anchor+quote) complete={five_tuple_ok}; {len(np_doc['dedup_log'])} duplicate(s) merged"},
        {"check": "uncertainty_honestly_declared", "status": "pass" if unc_synced else "warn",
         "detail": f"not_reported={len(res['not_reported'])}, uncertainty={len(res['uncertainty'])}, conflicts={len(res['conflicts'])}"},
    ]
    has_fail = any(c["status"] == "fail" for c in checks)
    has_warn = any(c["status"] == "warn" for c in checks)
    res["verification"] = {
        "overall": ("incomplete" if np_doc["count"] == 0 else ("fail" if has_fail else ("pass_with_warnings" if has_warn else "pass"))),
        "checks": checks,
    }

    res["artifacts"] = {
        "nanopubs_json": "nanopubs.json",
        "nanopubs_trig": "nanopubs.trig",
        "nanopubs_nq": "nanopubs.nq",
        "nanopubs_md": "nanopubs.md",
        "assertions_jsonl": "assertions.jsonl",
        **({"qa_report_json": "qa_report.json"} if qa else {}),
    }
    res["change_log"].append({
        "at": utc_now(), "action": "finalize", "status": res["status"],
        "nanopubs": np_doc["count"], "dedup_merged": len(np_doc["dedup_log"]),
    })
    save_json(a.out, res)
    print(json.dumps({"action": "finalize", "out": os.path.abspath(a.out), "status": res["status"],
                      "case_status": res["case_status"],
                      "nanopubs": np_doc["count"], "dedup_merged": len(np_doc["dedup_log"]),
                      "qa_all_passed": qa.get("all_passed") if qa else None,
                      **({"next_action": "Write /app/work/semantic_review.json for unadjudicated warnings and re-run finalize"} if unadjudicated else {})},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_validate(case_path: str, result_path: str):
    case = load_json(case_path)
    res = load_json(result_path)
    errors, warnings = [], []
    if res.get("case_id") != case_id_of(case):
        errors.append(f"case_id mismatch: got {res.get('case_id')!r}, expected {case_id_of(case)!r}")
    not_rep = {str(x.get("field", x) if isinstance(x, dict) else x) for x in (res.get("not_reported") or [])}
    for k in extract_contract_keys(case):
        if k not in res:
            errors.append(f"missing output_contract field: {k}")
        elif res[k] is None and res.get("status") not in ("refused", "failed") and k not in not_rep:
            errors.append(f"output_contract field '{k}' is null and not listed in not_reported")
    if res.get("status") not in VALID_STATUSES:
        errors.append(f"invalid status: {res.get('status')!r}")
    if res.get("status") == "success" and not res.get("evidence"):
        errors.append("status=='success' but evidence list is empty")
    if PLACEHOLDER_RE.search(json.dumps(res, ensure_ascii=False)):
        errors.append("TODO/TBD/PLACEHOLDER found in result.json")
    known_ids = {n.get("np_id") for n in (res.get("nanopublications") or []) if isinstance(n, dict)}
    known_ids.update(d.get("np_id") for d in (res.get("dropped_log") or []) if isinstance(d, dict))
    known_ids.update(d.get("merged_from") for d in (res.get("dedup_log") or []) if isinstance(d, dict))
    if isinstance(res.get("provenance_and_changes"), dict):
        known_ids.update(d.get("merged_from") for d in (res["provenance_and_changes"].get("dedup_log") or []) if isinstance(d, dict))
    for r in (res.get("semantic_review") or []):
        if isinstance(r, dict) and r.get("np_id") and known_ids and r["np_id"] not in known_ids:
            errors.append(f"semantic_review references unknown np_id '{r['np_id']}'")
    print(json.dumps({"valid": not errors, "errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("init"); pi.add_argument("--case", required=True); pi.add_argument("--out", required=True)
    pf = sub.add_parser("finalize")
    pf.add_argument("--case", required=True); pf.add_argument("--source", default=None)
    pf.add_argument("--nanopubs", default=None); pf.add_argument("--out", required=True)
    pf.add_argument("--vocab", default=DEFAULT_VOCAB); pf.add_argument("--qa", default=None)
    pf.add_argument("--answers", default=None); pf.add_argument("--semantic-review", default=None)
    pf.add_argument("--out-dir", default=None)
    pv = sub.add_parser("validate"); pv.add_argument("--case", required=True); pv.add_argument("--result", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "init":
        return cmd_init(a.case, a.out)
    if a.cmd == "finalize":
        return cmd_finalize(a)
    if a.cmd == "validate":
        return cmd_validate(a.case, a.result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
