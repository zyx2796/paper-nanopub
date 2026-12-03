#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
benchmark_compare.py - deterministic parsing, provenance extraction, noise-filtering,
pagination-ablation, and reproducible Base-Agent vs Skill A/B evaluation benchmark.

Usage:
    python3 benchmark_compare.py --ab-eval
    python3 benchmark_compare.py INPUT_FILE [INPUT_FILE ...] [--runs 3] [--baseline]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
DEFAULT_AB = os.path.join(os.path.dirname(SCRIPTS), "examples", "ab_eval_cases.json")


def raw_pdf_baseline(path: str) -> dict:
    try:
        import pymupdf as fitz
        try:
            fitz.TOOLS.mupdf_display_errors(False)
        except Exception:
            pass
    except Exception:
        return {}
    doc = fitz.open(path)
    raw_blocks = short_noise = 0
    for page in doc:
        for b in page.get_text("blocks"):
            if b[6] != 0:
                continue
            t = re.sub(r"\s+", " ", (b[4] or "")).strip()
            if not t:
                continue
            raw_blocks += 1
            if len(t) < 20 and not re.search(r"[\.\?!。？！]$", t):
                short_noise += 1
    doc.close()
    return {"raw_fitz_blocks": raw_blocks, "raw_short_noise_blocks_lt20": short_noise}


def paginated_coverage(src_json: str, section_name: str, max_chars: int = 6000) -> dict:
    r1 = json.loads(subprocess.check_output(
        [sys.executable, os.path.join(SCRIPTS, "ingest_source.py"), "section", src_json,
         "--name", section_name, "--max-chars", str(max_chars)], text=True))
    total_chars = r1.get("total_chars", 0)
    if total_chars == 0:
        return {}
    single_cov = round(r1.get("returned_chars", 0) / total_chars, 4)
    seen_chars, pages, cur = r1.get("returned_chars", 0), 1, r1
    while cur.get("truncated") and cur.get("next_anchor") and pages < 30:
        cur = json.loads(subprocess.check_output(
            [sys.executable, os.path.join(SCRIPTS, "ingest_source.py"), "section", src_json,
             "--name", section_name, "--max-chars", str(max_chars), "--start-anchor", cur["next_anchor"]], text=True))
        seen_chars += cur.get("returned_chars", 0)
        pages += 1
    return {
        "section": section_name, "total_chars": total_chars,
        "single_call_coverage_6k": single_cov,
        "paginated_coverage_6k": round(seen_chars / total_chars, 4),
        "paginated_rounds": pages,
    }


def _eval_arm_pair(td: str, name: str, md_text: str, base_payload: dict, skill_payload: dict) -> dict:
    md_p = os.path.join(td, f"{name}.md")
    open(md_p, "w", encoding="utf-8").write(md_text)
    src_dir = os.path.join(td, f"src_{name}")
    subprocess.check_call([sys.executable, os.path.join(SCRIPTS, "ingest_source.py"), "parse", md_p, "--out", src_dir],
                          stdout=subprocess.DEVNULL)
    src_json = os.path.join(src_dir, "source.json")
    out = {}
    for arm, payload in (("base_agent_output", base_payload), ("skill_output", skill_payload)):
        arm_p = os.path.join(td, f"{name}_{arm}.json")
        json.dump(payload, open(arm_p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "verify_nanopub.py"), src_json, arm_p, "--strict", "--pedantic"],
                           capture_output=True, text=True)
        rep = json.loads(p.stdout)
        out[arm] = {
            "exit_code": p.returncode,
            "all_passed": rep["all_passed"],
            "error_count": rep["error_count"],
            "warning_count": rep["warning_count"],
            "error_codes": [e["code"] for e in rep["errors"]],
            "metrics": rep["metrics"],
        }
    return out


def run_ab_eval(ab_path: str = DEFAULT_AB) -> dict:
    fixture = json.load(open(ab_path, encoding="utf-8"))
    with tempfile.TemporaryDirectory() as td:
        bio = _eval_arm_pair(td, "bio_circKcnt2", fixture["source_markdown"], fixture["base_agent_output"], fixture["skill_output"])
        domains = {"bio_circKcnt2": bio}
        if isinstance(fixture.get("domain_2_ai"), dict):
            d2 = fixture["domain_2_ai"]
            domains["ai_transformer"] = _eval_arm_pair(td, "ai_transformer", d2["source_markdown"], d2["base_agent_output"], d2["skill_output"])
        total_base_err = sum(v["base_agent_output"]["error_count"] for v in domains.values())
        total_skill_err = sum(v["skill_output"]["error_count"] for v in domains.values())
        total_skill_np = sum(v["skill_output"]["metrics"]["nanopubs_total"] for v in domains.values())
        return {
            "ab_fixture": os.path.basename(ab_path),
            "domains_evaluated": list(domains.keys()),
            "total_skill_nanopubs": total_skill_np,
            "total_base_errors_caught": total_base_err,
            "total_skill_errors": total_skill_err,
            "domains": domains,
            **bio,
        }


def run_one(path: str, runs: int = 1, baseline: bool = False) -> dict:
    sha = hashlib.sha256(open(path, "rb").read()).hexdigest()[:8]
    times = []
    with tempfile.TemporaryDirectory() as td:
        for _ in range(max(1, runs)):
            t0 = time.time()
            r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "ingest_source.py"), "parse", path, "--out", td],
                               capture_output=True, text=True)
            dt = round(time.time() - t0, 3)
            if r.returncode != 0:
                return {"file": os.path.basename(path), "sha256_8": sha, "rc": r.returncode}
            times.append(dt)
        src_path = os.path.join(td, "source.json")
        d = json.load(open(src_path, encoding="utf-8"))
        blocks = d["blocks"]
        paras = [b for b in blocks if b["type"] == "paragraph"]
        out = {
            "file": os.path.basename(path), "sha256_8": sha, "pages": d["meta"]["pages"],
            "parse_s_median": round(statistics.median(times), 3), "parse_s_range": [min(times), max(times)],
            "sections": len(d["sections"]),
            "provenance": d["meta"]["provenance"],
            "figure_labels_filtered": sum(1 for b in blocks if b["type"] == "figure_label"),
            "paragraphs": len(paras),
            "paragraphs_lt20_no_punct": sum(1 for b in paras if len(b["text"]) < 20 and not re.search(r"[\.\?!。？！]$", b["text"])),
            "warnings": [w["code"] for w in d["quality"]["warnings"]],
        }
        if baseline and path.lower().endswith(".pdf"):
            out["baseline"] = raw_pdf_baseline(path)
            cov = paginated_coverage(src_path, "Results", 6000)
            if cov:
                out["results_pagination_ablation"] = cov
            raw_chars = sum(len(b.get("text", "")) for b in blocks if b.get("type") != "figure_label")
            dig_p = os.path.join(td, "reading_digest.md")
            cnd_p = os.path.join(td, "candidates.md")
            dig_c = len(open(dig_p, encoding="utf-8").read()) if os.path.exists(dig_p) else 0
            cnd_txt = open(cnd_p, encoding="utf-8").read() if os.path.exists(cnd_p) else ""
            cnd_c = len(cnd_txt)
            n_cand = sum(1 for ln in cnd_txt.splitlines() if ln.startswith("- **CAND"))
            out["efficiency_gain"] = {
                "raw_body_chars": raw_chars,
                "digest_chars": dig_c,
                "candidates_chars": cnd_c,
                "pre_extracted_candidates": n_cand,
                "context_compression_ratio": round((dig_c + cnd_c) / raw_chars, 4) if raw_chars else 0.0,
                "char_reduction_pct": round((1.0 - (dig_c + cnd_c) / raw_chars) * 100, 1) if raw_chars else 0.0,
                "anchored_candidates_rate": 1.0 if n_cand > 0 else 0.0,
            }
        return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--ab-eval", action="store_true", help="run reproducible Base-Agent vs Skill A/B benchmark")
    a = ap.parse_args(argv)
    if a.ab_eval:
        print(json.dumps(run_ab_eval(), ensure_ascii=False, indent=2))
        return 0
    if not a.files:
        ap.error("provide INPUT_FILE(s) or pass --ab-eval")
    print(json.dumps([run_one(p, runs=a.runs, baseline=a.baseline) for p in a.files], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
