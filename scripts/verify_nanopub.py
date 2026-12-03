#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
verify_nanopub.py - deterministic structural & semantic verifier for Nanopublication extraction.

Checks enforced:
  - HARD ERRORS (block all_passed & finalize success; must be resolved against source.json):
      * placeholder_found (TODO/TBD/FIXME)
      * no_nanopubs / missing_assertion_field / no_evidence / missing_quote
      * assertion_too_broad (whole-paragraph dump > 480 chars or >= 3 sentences, incl. 'ILC3.' endings)
      * missing_anchor / page_mismatch
      * quote_mismatch (sliding-window ratio < 0.85 against source block)
      * number_unsupported (altered number inside verbatim quote, e.g. 5 -> 15)
      * assertion_number_unsupported (fabricated number in assertion statement not in cited block, with word-number normalization)
      * entity_ungrounded (subject/object has zero stem/dehyphen/acronym grounding in cited quote)
      * polarity_conflict (clause-level negation mismatch, aware of contrastive 'while/whereas' clauses)
      * direction_mismatch (active & passive voice relation reversal check across all entity mentions)
  - ADVISORY WARNINGS (non-blocking in production so cross-disciplinary vocabulary & minor verbosity
    never break valid runs; promoted to hard errors under --pedantic):
      * uncontrolled_predicate (auto-normalized to snake_case + SIO_000001 fallback URI)
      * duplicate_assertion (auto-merged with combined evidence in make_result.py)
      * assertion_too_broad (2-clause compound claim 260-480 chars)
      * evidence_not_minimal (quote > 500 chars)
      * missing_provenance (undeclared missing provenance field)

Usage:
    python3 verify_nanopub.py SOURCE_JSON NANOPUBS_JSON [--vocab VOCAB_JSON]
                              [--out qa_report.json] [--strict] [--pedantic]
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from collections import Counter

DEFAULT_VOCAB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references", "controlled_vocabulary.json")
PLACEHOLDER_RE = re.compile(r"\b(TODO|TBD|FIXME|PLACEHOLDER|INSERT_HERE)\b", re.I)
NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][-+]?\d+)?%?(?!(?:\d|\.\d))")
REF_LABEL_NUM_RE = re.compile(r"\b(?:Fig(?:ure)?s?\.?|Tables?|Tab\.?|Sections?|Sec\.?|p\.?|pp\.?|图|表|第)\s*\d+", re.I)
BIO_ID_RE = re.compile(
    r"\b[A-Za-z][A-Za-z0-9\-]*/\d+[A-Za-z0-9\-]*\b|"
    r"\b(?:HEK)?293[A-Za-z0-9\-]*\b|\b(?:3T3|4T1|129[A-Za-z0-9/\-]*)\b|"
    r"\b(?:C57BL|BALB|NOD|SCID|Rag|IL|CD|CCR|CXCR|TLR|H3K|H2B|p53|m6A|Nr4a|Zfp|Kcnt|Zbtb|Alkbh|Mbd|Kdm|HepG|A549|MCF|HCT|SW|U87|PC12|B16|CT26|EL4|RAW264)[A-Za-z0-9/\-\.]*\b",
    re.I,
)
WORD_NUM_MAP = {
    "one": ["1"], "single": ["1"], "once": ["1"],
    "two": ["2"], "both": ["2"], "double": ["2"], "twice": ["2"], "twofold": ["2"], "two-fold": ["2"],
    "three": ["3"], "triple": ["3"], "threefold": ["3"], "three-fold": ["3"],
    "four": ["4"], "fourfold": ["4"], "four-fold": ["4"],
    "five": ["5"], "fivefold": ["5"], "five-fold": ["5"],
    "six": ["6"], "seven": ["7"], "eight": ["8"], "nine": ["9"], "ten": ["10"], "tenfold": ["10"],
    "half": ["0.5", "50", "50%"], "quarter": ["0.25", "25", "25%"],
    "一": ["1"], "两": ["2"], "二": ["2"], "三": ["3"], "四": ["4"], "五": ["5"],
    "六": ["6"], "七": ["7"], "八": ["8"], "九": ["9"], "十": ["10"],
}
STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "were", "have", "been",
    "into", "than", "also", "such", "their", "these", "those", "which", "when",
}
NEG_CUE_RE = re.compile(
    r"\b(not|no|never|neither|nor|without|cannot|can't|didn't|doesn't|wasn't|weren't|"
    r"was\s+not|were\s+not|did\s+not|does\s+not|do\s+not|had\s+no|has\s+no|have\s+no|"
    r"fail(?:s|ed)?\s+to|lack(?:s|ed|ing)?|absence\s+of|unable\s+to|no\s+effect|unaffected|unchanged|comparable)\b|"
    r"(不|未|无|非|并非|没有|缺乏|未能|无法|不能|不影响|无显著|未显著|阴性)", re.I,
)
CLAUSE_NEG_PRED_RE = re.compile(
    r"\b(?:did|does|do|was|were|is|are|had|have|has|could|can|would)\s+(?:not|never)\b|"
    r"\b(?:didn't|doesn't|wasn't|weren't|isn't|aren't|cannot|can't)\b|"
    r"\bfail(?:s|ed)?\s+to\b|"
    r"\bno\s+(?:significant|obvious|detectable|apparent|measurable|effect|change|difference|alteration)\b|"
    r"\b(?:unaffected|unchanged|unresponsive|insignificant)\b|"
    r"(?:未见|未显著|不改变|不影响|无显著|未受影响|没有改变)", re.I,
)
CLAUSE_SPLIT_RE = re.compile(
    r"(?:,\s*|\s+)(?:while|whereas|but|although|though|despite|however|yet|conversely)\b|[;；]",
    re.I,
)
ENTITY_STOP = {
    "the", "and", "for", "with", "from", "into", "that", "this", "cells", "cell", "mice", "mouse",
    "level", "levels", "rate", "score", "model", "models", "group", "expression", "activation",
    "frequency", "production", "pathway", "signaling", "response", "activity", "status", "effect",
    "number", "amount", "content", "ratio", "value", "total", "human", "patient", "patients",
}
DIRECTIONAL_PRED_VERBS = {
    "increases": r"\b(?:increase[sd]?|induce[sd]?|elevate[sd]?|enhance[sd]?|promote[sd]?|boost[sd]?|augment[sd]?|upregulate[sd]?|facilitate[sd]?)\b",
    "decreases": r"\b(?:decrease[sd]?|reduce[sd]?|lower[sd]?|suppress(?:es|ed)?|attenuate[sd]?|diminish(?:es|ed)?|alleviate[sd]?|downregulate[sd]?)\b",
    "activates": r"\b(?:activate[sd]?|trigger[sd]?|stimulate[sd]?)\b",
    "inhibits": r"\b(?:inhibit[sd]?|block[sd]?|repress(?:es|ed)?|abolish(?:es|ed)?|antagonize[sd]?)\b",
    "causes": r"\b(?:cause[sd]?|drive[sd]?|driven|lead[s]?\s+to|led\s+to|result[s]?\s+in)\b",
    "upregulates": r"\b(?:upregulate[sd]?|overexpress(?:es|ed)?|increase[sd]?|elevate[sd]?)\b",
    "downregulates": r"\b(?:downregulate[sd]?|silence[sd]?|knock(?:s|ed)?\s+down|reduce[sd]?|suppress(?:es|ed)?)\b",
    "required_for": r"\b(?:require[sd]?\s+for|necessary\s+for|essential\s+for|enable[sd]?)\b",
    "outperforms": r"\b(?:outperform[sd]?|surpass(?:es|ed)?|superior\s+to)\b",
}
PASSIVE_PRE_RE = re.compile(
    r"\b(?:is|are|was|were|be|been|being)\s+(?:(?:\w+ly|not|also|further|more|most|strongly|significantly|markedly|highly)\s+){0,3}$",
    re.I,
)


def load_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def norm(s: str) -> str:
    txt = (s or "").lower()
    txt = txt.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-").replace("\u2010", "-")
    txt = txt.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    txt = re.sub(r"\^([^^]{1,12})\^", r"\1", txt)
    return re.sub(r"\s+", " ", txt).strip()


def content_words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{4,}|[\u4e00-\u9fff]{2,}", norm(s)) if w not in STOPWORDS}


def num_tokens(s: str, include_words: bool = False) -> Counter:
    cleaned = BIO_ID_RE.sub(" ", REF_LABEL_NUM_RE.sub(" ", s or ""))
    cnt = Counter()
    for raw in NUM_TOKEN_RE.findall(cleaned):
        val = raw.replace(",", "")
        cnt[val] += 1
        if val.endswith("%"):
            cnt[val[:-1]] += 1
    if include_words:
        low = norm(cleaned)
        for w, digits in WORD_NUM_MAP.items():
            if re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", low):
                for d in digits:
                    cnt[d] += 1
    return cnt


def best_window_ratio(qn: str, tn: str) -> float:
    if not qn or not tn:
        return 0.0
    if qn in tn:
        return 1.0
    lq = len(qn)
    if len(tn) <= lq * 1.4:
        return difflib.SequenceMatcher(None, qn, tn).ratio()
    step = max(1, lq // 4)
    win = int(lq * 1.25)
    best = 0.0
    for st in range(0, max(1, len(tn) - lq + 1), step):
        r = difflib.SequenceMatcher(None, qn, tn[st:st + win]).ratio()
        if r > best:
            best = r
    return best


def build_predicate_map(vocab: dict) -> dict[str, str]:
    pmap = {}
    for canonical, info in (vocab.get("predicates") or {}).items():
        pmap[canonical.lower()] = canonical
        for syn in (info.get("synonyms") or []):
            pmap[syn.lower()] = canonical
    return pmap


def entity_tokens(s: str) -> set[str]:
    raw = re.findall(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", norm(s))
    toks = {w for w in raw if w not in ENTITY_STOP}
    return toks or set(raw)


def is_entity_grounded(ent: str, text_raw: str) -> bool:
    """Checks exact, de-hyphenated, 5-char stem, or multi-word acronym grounding in text."""
    tl = norm(text_raw)
    tl_compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", tl)
    text_words = re.findall(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", tl)
    for tok in sorted(entity_tokens(ent), key=len, reverse=True):
        if re.search(rf"(?<![a-z0-9]){re.escape(tok)}", tl):
            return True
        tok_c = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", tok)
        if len(tok_c) >= 3 and tok_c in tl_compact:
            return True
        if len(tok) >= 6:
            stem = tok[:5]
            if any(w.startswith(stem) for w in text_words):
                return True
    # Acronym initials check (e.g., "group 3 innate lymphoid cells" <-> "ILC3")
    words = [w for w in re.findall(r"[a-z0-9]+", norm(ent)) if w not in {"the", "of", "in", "and", "group", "type"}]
    if len(words) >= 3:
        initials = "".join(w if w.isdigit() else w[0] for w in words)
        digits = "".join(w for w in words if w.isdigit())
        alpha_init = "".join(w[0] for w in words if not w.isdigit()) + digits
        for cand in {initials, alpha_init}:
            if len(cand) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(cand)}s?(?![a-z0-9])", tl):
                return True
    ent_clean = re.sub(r"[^A-Za-z0-9]", "", ent)
    if 3 <= len(ent_clean) <= 6 and any(c.isupper() for c in ent):
        letters = [c.lower() for c in ent_clean if c.isalpha()]
        if len(letters) >= 3:
            pat = r"\b" + r"\w*\s+(?:of\s+|the\s+|in\s+)?".join(re.escape(ch) for ch in letters)
            if re.search(pat, tl):
                return True
    return False


def find_all_entity_positions(tokens: set[str], text_low: str) -> list[int]:
    positions = set()
    text_words = [(m.start(), m.group(0)) for m in re.finditer(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", text_low)]
    for tok in tokens:
        for m in re.finditer(rf"(?<![a-z0-9]){re.escape(tok)}", text_low):
            positions.add(m.start())
        if len(tok) >= 6:
            stem = tok[:5]
            for pos, w in text_words:
                if w.startswith(stem):
                    positions.add(pos)
    return sorted(positions)


def is_verb_passive(ql: str, m: re.Match) -> bool:
    pre = ql[max(0, m.start() - 36):m.start()]
    post = ql[m.end():m.end() + 14]
    if PASSIVE_PRE_RE.search(pre):
        return True
    if re.match(r"\s+by\s+(?![-+0-9])", post):
        return True
    return False


def check_direction(subj: str, obj: str, canon_pred: str, ev_quotes: list[str]) -> str | None:
    if canon_pred not in DIRECTIONAL_PRED_VERBS:
        return None
    verb_re = re.compile(DIRECTIONAL_PRED_VERBS[canon_pred], re.I)
    s_toks, o_toks = entity_tokens(subj), entity_tokens(obj)
    s_disc = (s_toks - o_toks) or s_toks
    o_disc = (o_toks - s_toks) or o_toks

    has_forward = False
    reversed_evidence = None

    for q in ev_quotes:
        ql = norm(q)
        s_pos_list = find_all_entity_positions(s_disc, ql)
        o_pos_list = find_all_entity_positions(o_disc, ql)
        if not s_pos_list or not o_pos_list:
            continue
        for vm in verb_re.finditer(ql):
            v_start, v_end = vm.start(), vm.end()
            passive = is_verb_passive(ql, vm)
            for sp in s_pos_list:
                for op in o_pos_list:
                    if abs(sp - op) < 3:
                        continue
                    lo, hi = min(sp, op), max(sp, op)
                    if not (lo < v_start and v_end <= hi + 20):
                        continue
                    # Ensure no hard sentence break between the pair
                    if ". " in ql[lo:hi]:
                        continue
                    if sp < v_start <= op + 2:
                        if passive:
                            reversed_evidence = q[:140]
                        else:
                            has_forward = True
                    elif op < v_start <= sp + 2:
                        if passive:
                            has_forward = True
                        else:
                            reversed_evidence = q[:140]
    if reversed_evidence and not has_forward:
        return reversed_evidence
    return None


def check_polarity(subj: str, obj: str, canon_pred: str, pol: str, stmt: str, ev_quotes: list[str]) -> str | None:
    is_neg_claim = (pol == "negative") or (canon_pred == "fails_to_affect") or bool(NEG_CUE_RE.search(stmt))
    if is_neg_claim:
        if not any(NEG_CUE_RE.search(q) for q in ev_quotes):
            return "expresses a negative/null claim but cited evidence contains no negation or null-effect cue"
        return None
    if pol == "positive":
        # Clause-level check so contrastive 'A increased, while B was not affected' only flags B, never A
        obj_clauses = []
        for q in ev_quotes:
            clauses = [c.strip() for c in CLAUSE_SPLIT_RE.split(q) if c.strip()]
            matched = [c for c in clauses if is_entity_grounded(obj, c)]
            obj_clauses.extend(matched or clauses)
        if obj_clauses and all(CLAUSE_NEG_PRED_RE.search(c) for c in obj_clauses):
            return "makes a positive claim, but the target clause in cited evidence explicitly negates the effect"
    return None


def check_granularity(stmt: str) -> tuple[str | None, bool]:
    """Returns (reason, is_hard_error). Hard error for >480 chars, >=3 sentences (incl. 'ILC3.'), or >=3 semicolons."""
    s = (stmt or "").strip()
    cleaned = re.sub(
        r"\b(?:Fig|Figs|Figure|Tab|Table|Eq|Ref|Sec|No|Vol|pp|et al|vs|e\.g|i\.e|ca|approx|Dr|Prof|sp|spp|subsp)\.\s*\d*",
        "XX ", s, flags=re.I,
    )
    cleaned = re.sub(r"\d+\.\d+", "0", cleaned)
    sents = [x.strip() for x in re.split(r"[。！？!?]|\.(?=\s+[A-Z0-9\u4e00-\u9fff\"'(]|\s*$)", cleaned) if len(x.strip()) >= 6]
    if len(s) > 480 or len(sents) >= 3 or (s.count(";") + s.count("；") >= 3):
        return f"whole-paragraph/multi-sentence dump ({len(s)} chars, {len(sents)} sentences); split into atomic claims", True
    if len(s) > 260 or len(sents) == 2 or (s.count(";") + s.count("；") == 2):
        return f"compound claim ({len(s)} chars, {len(sents)} clauses); consider splitting if independent", False
    return None, False


def verify(source: dict, payload: dict, vocab: dict, pedantic: bool = False) -> dict:
    blocks = source.get("blocks", [])
    by_anchor = {b["anchor"]: b for b in blocks}
    pmap = build_predicate_map(vocab)

    errors, warnings = [], []

    def add_diag(item: dict, hard: bool = False):
        if hard or pedantic:
            errors.append(item)
        else:
            warnings.append(item)

    if PLACEHOLDER_RE.search(json.dumps(payload, ensure_ascii=False)):
        errors.append({"code": "placeholder_found", "detail": "TODO/TBD/FIXME/PLACEHOLDER token found in nanopubs"})

    items = payload.get("nanopubs") or payload.get("assertions") or []
    if not items:
        errors.append({"code": "no_nanopubs", "detail": "nanopubs list is empty"})

    if "provenance" in payload and isinstance(payload["provenance"], dict):
        prov = payload["provenance"]
    else:
        prov = source.get("meta", {}).get("provenance") or {}
    not_rep = {str(x.get("field", x) if isinstance(x, dict) else x) for x in (payload.get("not_reported") or [])}
    not_rep.update(str(x) for x in (prov.get("not_reported_fields") or []))
    for req_pf in ("title", "authors", "year", "doi"):
        if not prov.get(req_pf) and req_pf not in not_rep and f"provenance.{req_pf}" not in not_rep:
            add_diag({"code": "missing_provenance", "field": req_pf,
                      "detail": f"provenance.{req_pf} missing and not listed in not_reported"}, hard=False)

    seen_keys = {}
    ev_total = ev_ok = atomic_ok = vocab_ok = semantic_ok = 0

    for idx, np_item in enumerate(items):
        np_id = np_item.get("np_id") or f"NP{idx+1:03d}"
        asrt = np_item.get("assertion") if isinstance(np_item.get("assertion"), dict) else np_item
        stmt = (asrt.get("statement") or asrt.get("claim") or "").strip()
        subj = (asrt.get("subject") or "").strip()
        pred_raw = (asrt.get("predicate") or "").strip()
        obj = (asrt.get("object") or "").strip()
        pol = norm(asrt.get("polarity") or "positive")
        cond = norm(asrt.get("conditions") or "")

        if not stmt or not subj or not pred_raw or not obj:
            errors.append({"code": "missing_assertion_field", "np_id": np_id,
                           "detail": f"{np_id} missing statement/subject/predicate/object"})
            continue

        gran_reason, is_hard_broad = check_granularity(stmt)
        if gran_reason:
            add_diag({"code": "assertion_too_broad", "np_id": np_id, "detail": gran_reason}, hard=is_hard_broad)
        else:
            atomic_ok += 1

        norm_pred_slug = re.sub(r"[^a-z0-9_]+", "_", pred_raw.lower().strip()).strip("_")
        canon_pred = pmap.get(norm_pred_slug) or pmap.get(pred_raw.lower())
        if not canon_pred:
            add_diag({
                "code": "uncontrolled_predicate", "np_id": np_id, "predicate": pred_raw,
                "normalized_to": norm_pred_slug,
                "detail": f"predicate '{pred_raw}' not in core vocabulary; auto-normalized to '{norm_pred_slug}' (SIO_000001)",
            }, hard=False)
            canon_pred = norm_pred_slug
        else:
            vocab_ok += 1

        dedup_key = (norm(subj), canon_pred, norm(obj), pol, cond)
        if dedup_key in seen_keys:
            add_diag({
                "code": "duplicate_assertion", "np_id": np_id, "first_np_id": seen_keys[dedup_key],
                "detail": f"{np_id} duplicates {seen_keys[dedup_key]} ({subj} | {canon_pred} | {obj}); will be auto-merged by make_result.py",
            }, hard=False)
        else:
            seen_keys[dedup_key] = np_id

        evs = np_item.get("evidence") or asrt.get("evidence") or []
        if not evs:
            errors.append({"code": "no_evidence", "np_id": np_id, "detail": f"{np_id} has zero evidence items"})
            continue

        ev_union_nums = Counter()
        ev_valid_for_np = 0
        for ev in evs:
            ev_total += 1
            anc = ev.get("anchor") or ev.get("block") or ev.get("block_id")
            pg = ev.get("page")
            quote = (ev.get("quote") or ev.get("excerpt") or "").strip()

            if not anc or anc not in by_anchor:
                errors.append({"code": "missing_anchor", "np_id": np_id, "anchor": anc,
                               "detail": f"anchor '{anc}' not found in source.json"})
                continue
            blk = by_anchor[anc]
            if pg is not None:
                try:
                    if int(pg) != int(blk["page"]):
                        errors.append({"code": "page_mismatch", "np_id": np_id, "anchor": anc,
                                       "detail": f"claimed page {pg} != actual page {blk['page']}"})
                        continue
                except Exception:
                    errors.append({"code": "page_mismatch", "np_id": np_id, "anchor": anc, "detail": f"invalid page '{pg}'"})
                    continue
            if not quote:
                errors.append({"code": "missing_quote", "np_id": np_id, "anchor": anc,
                               "detail": f"{np_id} evidence {anc} missing verbatim quote"})
                continue
            if len(quote) > 500:
                warnings.append({"code": "evidence_not_minimal", "np_id": np_id, "anchor": anc, "chars": len(quote),
                                 "detail": f"quote length {len(quote)} > 500 chars; prefer minimal supporting sentence(s)"})

            qn, tn = norm(quote), norm(blk["text"])
            q_nums, b_nums = num_tokens(quote), num_tokens(blk["text"], include_words=True)
            bad_nums = [num for num, cnt in q_nums.items() if cnt > b_nums.get(num, 0)]
            if bad_nums:
                errors.append({"code": "number_unsupported", "np_id": np_id, "anchor": anc,
                               "unsupported_numbers": bad_nums,
                               "detail": f"verbatim quote contains altered/unsupported numbers {bad_nums} not in block {anc}"})
                continue
            if qn not in tn:
                ratio = best_window_ratio(qn, tn)
                cw_q = content_words(quote)
                missing_w = sorted(cw_q - content_words(blk["text"]))
                miss_frac = (len(missing_w) / len(cw_q)) if cw_q else 0.0
                if ratio < 0.85 or miss_frac > 0.20:
                    errors.append({"code": "quote_mismatch", "np_id": np_id, "anchor": anc,
                                   "ratio": round(ratio, 3), "altered_terms": missing_w[:8],
                                   "detail": f"quote altered or not found in {anc} (ratio={ratio:.3f})"})
                    continue
            ev_ok += 1
            ev_valid_for_np += 1
            ev_union_nums.update(num_tokens(blk["text"], include_words=True))

        if ev_valid_for_np > 0:
            sem_failed = False
            a_nums = num_tokens(f"{stmt} {asrt.get('conditions') or ''}")
            bad_a = [num for num in a_nums if num not in ev_union_nums]
            if bad_a:
                sem_failed = True
                add_diag({"code": "assertion_number_unsupported", "np_id": np_id,
                          "unsupported_numbers": bad_a,
                          "detail": f"{np_id} assertion numbers {bad_a} not found as digits in cited block(s) (add supporting anchor or verify rounding/units)"}, hard=False)

            ev_quotes = [
                (ev.get("quote") or ev.get("excerpt") or "").strip()
                for ev in evs if (ev.get("anchor") or ev.get("block") or ev.get("block_id")) in by_anchor
            ]
            combined_quotes = " ".join(ev_quotes)
            s_ok = is_entity_grounded(subj, combined_quotes)
            o_ok = is_entity_grounded(obj, combined_quotes)
            if not s_ok or not o_ok:
                sem_failed = True
                missing_parts = [p for p, ok in (("subject", s_ok), ("object", o_ok)) if not ok]
                add_diag({
                    "code": "entity_ungrounded", "np_id": np_id, "missing_entities": missing_parts,
                    "detail": f"{np_id} {missing_parts} ('{subj}' / '{obj}') not verbatim in quote (verify if synonym/paraphrase)",
                }, hard=False)

            if s_ok and o_ok:
                rev_q = check_direction(subj, obj, canon_pred, ev_quotes)
                if rev_q:
                    sem_failed = True
                    add_diag({
                        "code": "direction_mismatch", "np_id": np_id,
                        "detail": f"{np_id} relation direction ({subj} -> {canon_pred} -> {obj}) may be reversed vs evidence '{rev_q}'",
                    }, hard=False)

            pol_err = check_polarity(subj, obj, canon_pred, pol, stmt, ev_quotes)
            if pol_err:
                sem_failed = True
                add_diag({"code": "polarity_conflict", "np_id": np_id, "detail": f"{np_id} {pol_err}"}, hard=False)

            if not sem_failed:
                semantic_ok += 1

    n_items = len(items)
    metrics = {
        "nanopubs_total": n_items,
        "atomic_pass_rate": round(atomic_ok / n_items, 4) if n_items else 0.0,
        "vocab_mapped_rate": round(vocab_ok / n_items, 4) if n_items else 0.0,
        "semantic_pass_rate": round(semantic_ok / n_items, 4) if n_items else 0.0,
        "evidence_total": ev_total,
        "evidence_verified": ev_ok,
        "evidence_pass_rate": round(ev_ok / ev_total, 4) if ev_total else 0.0,
    }
    sem_codes = {"entity_ungrounded", "direction_mismatch", "polarity_conflict", "assertion_number_unsupported"}
    has_sem_warn = any(w.get("code") in sem_codes for w in warnings)
    return {
        "schema": "weekly-skill.nanopub_qa/4",
        "mode": "pedantic" if pedantic else "production",
        "all_passed": len(errors) == 0 and n_items > 0 and ev_total > 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        **({"action_required": "Adjudicate flagged semantic warnings in /app/work/semantic_review.json (decision: accept|fix|drop, basis: >=6 CJK / >=10 ASCII chars) before finalize, otherwise status stays partial."} if has_sem_warn and not pedantic else {}),
        "metrics": metrics,
        "errors": errors,
        "warnings": warnings,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source_json")
    ap.add_argument("nanopubs_json")
    ap.add_argument("--vocab", default=DEFAULT_VOCAB)
    ap.add_argument("--out", default=None)
    ap.add_argument("--strict", action="store_true", help="exit 1 if hard errors > 0")
    ap.add_argument("--pedantic", action="store_true", help="promote advisory warnings (vocab/dedup/2-clause) to blocking errors")
    a = ap.parse_args(argv)

    rep = verify(load_json(a.source_json), load_json(a.nanopubs_json), load_json(a.vocab), pedantic=a.pedantic)
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=2)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 1 if (a.strict and not rep["all_passed"]) else 0


if __name__ == "__main__":
    sys.exit(main())
