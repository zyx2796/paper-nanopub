#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ingest_source.py - layout-aware PDF/Markdown/TXT parser, provenance metadata extractor,
and paginated source reader for Nanopublication extraction.

Subcommands:
    inspect  [--input-dir /input] [--out work/case_brief.json]
    parse    INPUT_FILE [--out DIR] [--ocr auto|off|force] [--lang eng] [--max-pages N]
    section  OUTLINE_JSON --name SUBSTR [--max-chars 6000] [--start-anchor ANCHOR] [--offset N]
    search   OUTLINE_JSON --q QUERY [--regex] [--type TYPE] [--page N] [--limit 15]
    get      OUTLINE_JSON ANCHOR [ANCHOR ...] [--window 1]

Exit codes: 0 ok; 2 input missing or encrypted PDF; 3 no backend; 4 no extractable text.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict

VERSION = "5.0.0"

LIGATURES = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "\ufb05": "st", "\ufb06": "st", "\u00ad": "",
}
CAPTION_RE = re.compile(
    r"^\s*(Figure|Fig\.?|FIGURE|FIG\.?|Table|TABLE|Tab\.|Scheme|Algorithm|Chart|"
    r"Supplementary\s+(?:Figure|Table|Fig\.?)|Extended\s+Data\s+(?:Fig\.?|Table)|图|表)\s*"
    r"(S?\d+[A-Za-z]?|[IVX]+)\s*[\.:：\|]?", re.U)
INLINE_FIG_REF_RE = re.compile(
    r"^\s*(?:Figure|Fig\.?|FIGURE|FIG\.?|Table|TABLE|Tab\.|Supplementary\s+(?:Figure|Table|Fig\.?)|"
    r"Extended\s+Data\s+(?:Fig\.?|Table))\s*S?\d+[A-Za-z0-9,\s\-–—]*\)", re.U)
METHOD_NARRATIVE_RE = re.compile(
    r"\b(?:were\s+(?:cross-linked|lysed|incubated|washed|centrifuged|cultured|harvested|stained|injected|extracted|analyzed)|"
    r"we\s+(?:performed|used|analyzed|isolated|collected))\b", re.I)
HEADING_RE = re.compile(r"^\s*((?:\d+\.)*\d+\.?|[IVXLC]+\.|[A-H]\.|第[一二三四五六七八九十\d]+[章节部分])\s+\S")
KNOWN_HEADINGS = {
    "abstract", "introduction", "background", "related work", "method", "methods",
    "methodology", "materials and methods", "online methods", "star methods",
    "supplementary methods", "experimental procedures", "experimental", "experiments",
    "results", "results and discussion", "discussion", "conclusion", "conclusions",
    "summary", "limitations", "acknowledgments", "acknowledgements", "references",
    "bibliography", "appendix", "keywords", "data availability", "code availability",
    "author contributions", "competing interests", "reporting summary",
    "摘要", "关键词", "引言", "前言", "方法", "材料与方法", "结果", "讨论", "结论", "局限性", "参考文献", "致谢", "附录",
}
REF_HEADINGS = {"references", "bibliography", "参考文献", "literature cited"}
BANNER_WORDS = {
    "article", "research article", "letter", "review", "review article", "brief communication",
    "communication", "open", "open access", "nature communications", "nature immunology",
    "cellular & molecular immunology",
}
AXIS_TICK_RE = re.compile(r"^[\d\.\-\+%eE\s/,]+$")
GENOTYPE_RE = re.compile(r"\^\{?[+\-–/]+\}?")
URL_HEADER_RE = re.compile(r"^(?:https?://|www\.)\S+$", re.I)
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")


def norm_text(s: str) -> str:
    if not s:
        return ""
    for k, v in LIGATURES.items():
        s = s.replace(k, v)
    s = s.replace("\u00a0", " ").replace("\u2009", " ").replace("\u200b", "")
    return "".join(ch for ch in s if ch in "\t\n" or unicodedata.category(ch)[0] != "C" or (0xE000 <= ord(ch) <= 0xF8FF))


def is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (0x4E00 <= o <= 0x9FFF) or (0x3400 <= o <= 0x4DBF)


def join_lines(a: str, b: str) -> str:
    if not a:
        return b
    if not b:
        return a
    if a.endswith("-") and len(a) > 1 and a[-2].isalpha() and b[:1].islower():
        return a[:-1] + b
    if is_cjk(a[-1]) or is_cjk(b[0]):
        return a + b
    return a + " " + b


def is_caption_start(t: str) -> bool:
    return bool(CAPTION_RE.match(t)) and not bool(INLINE_FIG_REF_RE.match(t))


def classify_caption_block(t: str) -> str:
    if not is_caption_start(t):
        return "paragraph"
    m = CAPTION_RE.match(t)
    rest = t[m.end():].strip() if m else ""
    if len(t) <= 14 or len(re.findall(r"[A-Za-z\u4e00-\u9fff]", rest)) < 4:
        return "figure_label"
    if len(t) > 400 and re.match(r"^\s*(?:Table|TABLE|Tab\.)", t) and METHOD_NARRATIVE_RE.search(t):
        return "paragraph"
    if len(t) > 4500 and not re.search(r"\([a-h]\)|\b[a-h]\s+[A-Z]|Scale bar|Data are|[\|\.:：]", t[:250]):
        return "paragraph"
    return "caption"


def probe() -> dict:
    info = {"python": sys.version.split()[0], "version": VERSION, "modules": {}, "binaries": {}}
    for mod in ("pymupdf", "fitz", "pdfplumber", "pypdf", "PIL", "pytesseract"):
        try:
            m = __import__(mod)
            info["modules"][mod] = getattr(m, "__version__", None) or getattr(m, "VersionBind", None) or "present"
        except Exception:
            info["modules"][mod] = None
    for b in ("pdftotext", "pdftoppm", "tesseract"):
        info["binaries"][b] = shutil.which(b)
    return info


def split_spans_gutter_safe(spans, page_w):
    spans = sorted(spans, key=lambda s: s[0])
    out, cur = [], []
    for sp in spans:
        if cur:
            gap = sp[0] - cur[-1][2]
            size = max(cur[-1][5], sp[5], 1.0)
            cut_x = (cur[-1][2] + sp[0]) / 2.0
            in_mid = (0.44 * page_w <= cut_x <= 0.56 * page_w)
            in_center = (0.36 * page_w <= cut_x <= 0.64 * page_w)
            if (in_mid and gap > max(0.95 * size, 8.5)) or (in_center and gap > max(1.15 * size, 0.015 * page_w)) or gap > max(2.8 * size, 0.06 * page_w):
                out.append(cur)
                cur = []
        cur.append(sp)
    if cur:
        out.append(cur)
    lines = []
    for grp in out:
        sizes = [sp[5] for sp in grp if sp[4].strip()]
        base_size = max(sizes) if sizes else 0.0
        main_cys = [(sp[1] + sp[3]) / 2 for sp in grp if sp[4].strip() and sp[5] >= base_size * 0.85]
        base_cy = statistics.median(main_cys) if main_cys else 0.0
        text, prev_x1 = "", None
        for idx_sp, sp in enumerate(grp):
            t, ts = sp[4], sp[4].strip()
            script = None
            if idx_sp > 0 and base_size > 0 and 0 < sp[5] <= base_size * 0.82 and 0 < len(ts) <= 16 and main_cys:
                cy = (sp[1] + sp[3]) / 2
                if cy < base_cy - 0.16 * base_size:
                    script = "^"
                elif cy > base_cy + 0.16 * base_size:
                    script = "_"
            if prev_x1 is not None and not script and sp[0] - prev_x1 > 0.15 * max(sp[5], 1) and not text.endswith(" ") and not t.startswith(" "):
                text += " "
            if script:
                body = ts if len(ts) == 1 else "{" + ts + "}"
                text = text.rstrip() + f"{script}{body}" + (" " if t.endswith(" ") else "")
            else:
                text += t
            prev_x1 = sp[2]
        text = re.sub(r"\s+", " ", norm_text(text)).strip()
        if not text:
            continue
        w_sizes = [sp[5] for sp in grp for _ in range(max(1, len(sp[4].strip()))) if sp[4].strip()]
        lines.append({
            "x0": min(s[0] for s in grp), "y0": min(s[1] for s in grp),
            "x1": max(s[2] for s in grp), "y1": max(s[3] for s in grp), "text": text,
            "size": round(statistics.median(w_sizes), 2) if w_sizes else 0.0,
            "bold": all(s[6] for s in grp if s[4].strip()) if sizes else False, "src": "text",
        })
    return lines


def merge_same_baseline_fragments(lines, page_w):
    lines = sorted(lines, key=lambda l: (round((l["y0"] + l["y1"]) / 2, 1), l["x0"]))
    out = []
    for l in lines:
        merged = False
        cy = (l["y0"] + l["y1"]) / 2
        lh = max(l["y1"] - l["y0"], 1.0)
        for prev in reversed(out[-6:]):
            pcy = (prev["y0"] + prev["y1"]) / 2
            plh = max(prev["y1"] - prev["y0"], 1.0)
            gap = l["x0"] - prev["x1"]
            sz = max(prev["size"], l["size"], 8.0)
            cut_x = (prev["x1"] + l["x0"]) / 2
            across_gutter = (
                (0.40 * page_w <= cut_x <= 0.60 * page_w and gap > min(1.0 * sz, 9.0))
                or (prev["x1"] <= 0.505 * page_w and l["x0"] >= 0.495 * page_w and gap > 0.75 * sz)
            )
            if (abs(cy - pcy) <= 0.30 * min(lh, plh)
                    and abs((prev["size"] or sz) - (l["size"] or sz)) <= 0.7
                    and -1.5 <= gap <= max(1.45 * sz, 11.5)
                    and not across_gutter and prev["src"] == l["src"]):
                sep = "" if (is_cjk(prev["text"][-1]) or is_cjk(l["text"][0])) else " "
                prev["text"] = prev["text"].rstrip() + sep + l["text"].lstrip()
                prev["x1"] = max(prev["x1"], l["x1"])
                prev["y0"] = min(prev["y0"], l["y0"])
                prev["y1"] = max(prev["y1"], l["y1"])
                merged = True
                break
        if not merged:
            out.append(l)
    return out


def detect_columns(lines, page_w, body_size):
    body = [l for l in lines if len(l["text"]) >= 16 and body_size * 0.72 <= (l["size"] or body_size) <= body_size * 1.35]
    if len(body) < 6:
        return []
    xmin, xmax = min(l["x0"] for l in body), max(l["x1"] for l in body)
    span = xmax - xmin
    if span < 0.4 * page_w:
        return []
    narrow = [l for l in body if (l["x1"] - l["x0"]) < 0.56 * span]
    if len(narrow) < max(6, 0.30 * len(body)):
        return []
    bins = int(span) + 1
    occ = [0] * bins
    for l in narrow:
        for x in range(max(0, int(l["x0"] - xmin)), min(bins - 1, int(l["x1"] - xmin)) + 1):
            occ[x] += 1
    max_cross = max(1, int(0.08 * len(narrow)))
    gaps, x = [], 0
    while x < bins:
        if occ[x] <= max_cross:
            s = x
            while x < bins and occ[x] <= max_cross:
                x += 1
            if s > 0.22 * span and x < 0.78 * span and (x - s) >= 6:
                gaps.append((x - s, (s + x) / 2 + xmin))
        else:
            x += 1
    gaps.sort(key=lambda t: -t[0])
    chosen = []
    for _, g in gaps:
        if any(abs(g - p) < 0.25 * span for p in chosen):
            continue
        left_ls = [l for l in narrow if l["x1"] <= g]
        right_ls = [l for l in narrow if l["x0"] >= g]
        if len(left_ls) >= 3 and len(right_ls) >= 3:
            ly0, ly1 = min(l["y0"] for l in left_ls), max(l["y1"] for l in left_ls)
            ry0, ry1 = min(l["y0"] for l in right_ls), max(l["y1"] for l in right_ls)
            if min(ly1, ry1) - max(ly0, ry0) > 18:
                chosen.append(g)
                if len(chosen) == 2:
                    break
    return sorted(chosen)


def order_page(lines, page_w, body_size):
    gutters = detect_columns(lines, page_w, body_size)
    lines = sorted(lines, key=lambda l: (l["y0"], l["x0"]))
    if not gutters:
        for l in lines:
            l["col"] = 0
        return lines, 1
    out, region = [], []

    def col_of(l):
        for g in gutters:
            if l["x0"] < g - 2 and l["x1"] > g + 2:
                return -1
        return sum(1 for g in gutters if (l["x0"] + l["x1"]) / 2 > g)

    def flush():
        for c in range(len(gutters) + 1):
            out.extend(sorted([l for l in region if l["col"] == c], key=lambda l: (l["y0"], l["x0"])))
        region.clear()

    for l in lines:
        l["col"] = col_of(l)
        if l["col"] == -1:
            flush()
            out.append(l)
        else:
            region.append(l)
    flush()
    return out, len(gutters) + 1


def extract_provenance_meta(path: str, pdf_meta: dict, blocks: list[dict], raw_front_text: str = "") -> dict:
    sha = hashlib.sha256(open(path, "rb").read()).hexdigest()[:16]
    p1_text = " ".join(b["text"] for b in blocks if b["page"] == 1)[:5000]
    front_pool = f"{raw_front_text[:6000]} {p1_text}".strip()
    all_head = " ".join(b["text"] for b in blocks[:25])
    doi_m = DOI_RE.search(front_pool) or DOI_RE.search(all_head)
    doi = doi_m.group(1).rstrip(".,;)") if doi_m else (pdf_meta.get("doi") or None)

    year, year_source = None, None
    cdate = pdf_meta.get("creationDate") or pdf_meta.get("modDate") or ""
    ym_c = re.search(r"(?:D:)?(19\d{2}|20[0-3]\d)", cdate)
    ym_pub = re.search(
        r"(?:©|copyright|published|accepted|received|conference|proceedings|nips|neurips|icml|iclr|cvpr|acl|aaai)\b[^\n]{0,70}?(19\d{2}|20[0-3]\d)",
        front_pool, re.I,
    )
    ym_doi = re.search(r"10\.1038/[a-z0-9]+-0?(\d{2})-", doi or "", re.I)
    ym_arxiv = re.search(r"\barXiv\s*:\s*(\d{2})(?:0[1-9]|1[0-2])\.\d{4,5}\b", front_pool, re.I)
    ym_t = re.search(r"(?<![A-Za-z0-9])(19\d{2}|20[0-3]\d)(?![A-Za-z0-9])", p1_text)
    if ym_pub:
        year, year_source = int(ym_pub.group(1)), "publication_header"
    elif ym_doi and 1990 <= (2000 + int(ym_doi.group(1))) <= 2035:
        year, year_source = 2000 + int(ym_doi.group(1)), "doi_pattern"
    elif ym_arxiv and 2007 <= (2000 + int(ym_arxiv.group(1))) <= 2035:
        year, year_source = 2000 + int(ym_arxiv.group(1)), "arxiv_id"
    elif ym_t:
        year, year_source = int(ym_t.group(1)), "text_p1"
    # Never conflate PDF creationDate/modDate (e.g. a 2024 arXiv recompilation of a 2017 paper) with publication year!

    title = (pdf_meta.get("title") or "").strip()
    if not title or len(title) < 4 or re.match(r"^(?:untitled|microsoft|arxiv|document\d*)", title, re.I):
        # Prefer genuine heading on page 1 ONLY; never jump to page 13 figure headers when page 1 is image-only
        p1_h = next((b["text"] for b in blocks if b["page"] == 1 and b["type"] == "heading"
                     and 4 <= len(b["text"]) <= 180 and not HEADING_RE.match(b["text"])
                     and b["text"].lower() not in KNOWN_HEADINGS), None)
        p1_top = next((b["text"] for b in blocks[:4] if b["page"] == 1 and b["type"] in ("heading", "paragraph")
                       and 8 <= len(b["text"]) <= 120
                       and not re.search(r"[\.\?!。？！]$", b["text"].strip())
                       and not b["text"].lower().startswith(("provided proper attribution", "article", "open"))), None)
        title = p1_h or p1_top or None

    authors = []
    # Split on commas outside superscript braces first, then strip affiliation superscripts
    for b in blocks[:12]:
        if b["page"] <= 2 and b["type"] == "paragraph" and 10 <= len(b["text"]) <= 450:
            # Protect commas inside ^{1,2,3} before splitting
            masked = re.sub(r"\^\{([^}]+)\}", lambda m: "^" + m.group(1).replace(",", ";"), b["text"])
            if (masked.count(",") >= 2 or " and " in masked) and not re.search(r"\b(?:University|Institute|Department|Abstract|Introduction|correspondence|results|showed)\b", masked, re.I):
                parts = re.split(r",|\band\b|&", masked)
                cand = []
                for p in parts:
                    p_clean = re.sub(r"\^[^\s]+|[0-9\*†‡✉]+", "", p)
                    p_clean = re.sub(r"\s+", " ", p_clean).strip(" ,.;:")
                    if 3 <= len(p_clean) <= 40 and re.search(r"^[A-Z][a-z]+(?:\s+[A-Z]\.?)*\s+[A-Z][A-Za-z\-]+$", p_clean):
                        cand.append(p_clean)
                if len(cand) >= 2:
                    authors = cand[:20]
                    break
    if not authors and pdf_meta.get("author"):
        authors = [a.strip() for a in re.split(r"[;,]", pdf_meta["author"]) if a.strip()][:10]

    not_rep = []
    if not title:
        not_rep.append("title")
    if not authors:
        not_rep.append("authors")
    if not year:
        not_rep.append("year")
    if not doi:
        not_rep.append("doi")

    return {
        "title": title,
        "authors": authors or None,
        "year": year,
        **({"year_source": year_source} if year_source else {}),
        **({"pdf_creation_year": int(ym_c.group(1))} if (ym_c and not year) else {}),
        "doi": doi,
        "source_file": os.path.basename(path),
        "source_sha256_16": sha,
        "not_reported_fields": not_rep,
    }


def extract_pdf(path: str, out_dir: str, ocr_mode: str = "auto", lang: str = "eng", max_pages: int | None = None):
    try:
        import pymupdf as fitz
    except Exception:
        try:
            import fitz
        except Exception:
            fitz = None
    warnings, pdf_meta = [], {}
    if fitz is not None:
        try:
            fitz.TOOLS.mupdf_display_errors(False)
        except Exception:
            pass
        try:
            doc = fitz.open(path)
        except Exception as e:
            return {"fatal": "corrupt_pdf", "message": f"Failed to open PDF: {e}"}, 2
        if doc.needs_pass and not doc.authenticate(""):
            doc.close()
            return {"fatal": "encrypted", "message": "PDF requires a password"}, 2
        pdf_meta = dict(doc.metadata or {})
        n = min(doc.page_count, max_pages) if max_pages else doc.page_count
        sizes = [(doc[i].rect.width, doc[i].rect.height) for i in range(n)]
        pages_lines, page_q = [], []
        for i in range(n):
            page = doc[i]
            pw, _ = sizes[i]
            d = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP)
            ls = []
            for b in d.get("blocks", []):
                if b.get("type", 0) != 0:
                    continue
                for ln in b.get("lines", []):
                    if abs(ln.get("dir", (1, 0))[1]) > 0.3:
                        continue
                    spans = []
                    for s in ln.get("spans", []):
                        t = s.get("text", "")
                        if not t.strip():
                            continue
                        x0, y0, x1, y1 = s["bbox"]
                        bold = bool(s.get("flags", 0) & 16) or "bold" in s.get("font", "").lower()
                        spans.append((x0, y0, x1, y1, t, float(s.get("size", 0)), bold))
                    if spans:
                        ls.extend(split_spans_gutter_safe(spans, pw))
            ls = merge_same_baseline_fragments(ls, pw)
            n_chars = sum(len(l["text"].replace(" ", "")) for l in ls)
            q = {"page": i + 1, "chars": n_chars, "ocr": False}
            if n_chars < 25 and ocr_mode != "off":
                if shutil.which("tesseract"):
                    with tempfile.TemporaryDirectory() as td:
                        png = os.path.join(td, "p.png")
                        page.get_pixmap(dpi=250).save(png)
                        r = subprocess.run(["tesseract", png, "stdout", "-l", lang], capture_output=True, text=True, timeout=90)
                        if r.returncode == 0 and r.stdout.strip():
                            q["ocr"] = True
                            y_cur = 50.0
                            for oln in [x.strip() for x in r.stdout.splitlines() if x.strip()]:
                                ls.append({"x0": 50.0, "y0": y_cur, "x1": pw - 50.0, "y1": y_cur + 12.0,
                                           "text": norm_text(oln), "size": 10.0, "bold": False, "src": "ocr"})
                                y_cur += 14.0
                if not q["ocr"]:
                    warnings.append({"code": "unreadable_page", "page": i + 1, "detail": "no text layer and OCR unavailable"})
                    fdir = os.path.join(out_dir, "flagged_pages")
                    os.makedirs(fdir, exist_ok=True)
                    page.get_pixmap(dpi=150).save(os.path.join(fdir, f"page_{i+1}.png"))
            pages_lines.append(ls)
            page_q.append(q)
        doc.close()
        backend = "fitz"
    elif shutil.which("pdftotext"):
        r = subprocess.run(["pdftotext", path, "-"], capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            return {"fatal": "extract_failed", "message": r.stderr[:300]}, 2
        pages_lines, sizes, page_q = [], [], []
        for idx, pt in enumerate(r.stdout.split("\f")):
            if not pt.strip() and idx > 0:
                continue
            ls, y = [], 50.0
            for ln in pt.splitlines():
                if ln.strip():
                    ls.append({"x0": 50.0, "y0": y, "x1": 540.0, "y1": y + 12.0,
                               "text": norm_text(ln.strip()), "size": 10.0, "bold": False, "src": "text"})
                y += 14.0
            pages_lines.append(ls)
            sizes.append((612.0, 792.0))
            page_q.append({"page": idx + 1, "chars": len(pt.replace(" ", "")), "ocr": False})
        backend = "pdftotext"
    else:
        # Fallback 3: pypdf if installed; Fallback 4: pure Python stdlib zlib stream extractor
        pypdf_mod = None
        try:
            import pypdf as pypdf_mod
        except Exception:
            pass
        if pypdf_mod is not None:
            try:
                reader = pypdf_mod.PdfReader(path)
            except Exception as e:
                return {"fatal": "corrupt_pdf", "message": f"Failed to open PDF: {e}"}, 2
            if reader.is_encrypted and not reader.decrypt(""):
                return {"fatal": "encrypted", "message": "PDF requires a password"}, 2
            pages_lines, sizes, page_q = [], [], []
            n_pg = min(len(reader.pages), max_pages) if max_pages else len(reader.pages)
            for idx in range(n_pg):
                pt = reader.pages[idx].extract_text() or ""
                ls, y = [], 50.0
                for ln in pt.splitlines():
                    if ln.strip():
                        ls.append({"x0": 50.0, "y0": y, "x1": 540.0, "y1": y + 12.0,
                                   "text": norm_text(ln.strip()), "size": 10.0, "bold": False, "src": "text"})
                    y += 14.0
                pages_lines.append(ls)
                sizes.append((612.0, 792.0))
                page_q.append({"page": idx + 1, "chars": len(pt.replace(" ", "")), "ocr": False})
            backend = "pypdf"
        else:
            import zlib
            raw_b = open(path, "rb").read()
            if b"/Encrypt" in raw_b[:4096] or b"/Encrypt" in raw_b[-4096:]:
                return {"fatal": "encrypted", "message": "PDF requires a password"}, 2
            streams = re.findall(rb"stream\r?\n([\s\S]*?)\r?\nendstream", raw_b)
            texts = []
            for st in streams:
                try:
                    dec = zlib.decompress(st).decode("latin-1", errors="ignore")
                except Exception:
                    dec = st.decode("latin-1", errors="ignore")
                chunks = re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", dec)
                for arr in re.findall(r"\[([^\]]+)\]\s*TJ", dec):
                    chunks.extend(re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)", arr))
                if chunks:
                    texts.append(" ".join(chunks))
            if not texts:
                return {"fatal": "no_backend", "message": "No extractable text stream via stdlib fallback"}, 4
            pages_lines = [[{"x0": 50.0, "y0": 50.0 + 14.0 * k, "x1": 540.0, "y1": 62.0 + 14.0 * k,
                             "text": norm_text(t), "size": 10.0, "bold": False, "src": "stdlib_pdf"}
                            for k, t in enumerate(texts) if t.strip()]]
            sizes = [(612.0, 792.0)]
            page_q = [{"page": 1, "chars": sum(len(x["text"]) for x in pages_lines[0]), "ocr": False}]
            backend = "stdlib_pdf"

    weights = Counter()
    for p, ls in enumerate(pages_lines):
        h = sizes[p][1]
        for l in ls:
            if 5.5 <= (l["size"] or 0) <= 15.0 and 0.08 * h <= l["y0"] <= 0.92 * h and len(l["text"]) >= 15:
                weights[round(l["size"] * 2) / 2] += len(l["text"])
    body_size = float(weights.most_common(1)[0][0]) if weights else 10.0

    # Drop-cap recovery
    for p, ls in enumerate(pages_lines):
        drop_idx = set()
        for idx, l in enumerate(ls):
            ts = l["text"].strip()
            lh = l["y1"] - l["y0"]
            if len(ts) == 1 and ts.isupper() and (lh > 1.6 * body_size or (l["size"] or 0) > 1.5 * body_size):
                best = None
                for j, o in enumerate(ls):
                    if j != idx and 0 <= (o["x0"] - l["x1"]) <= 16 and l["y0"] - 4 <= o["y0"] <= l["y1"]:
                        if best is None or o["y0"] < best[0]:
                            best = (o["y0"], j)
                if best is not None:
                    o = ls[best[1]]
                    o["text"] = ts + o["text"]
                    o["x0"] = min(o["x0"], l["x0"])
                    drop_idx.add(idx)
        if drop_idx:
            pages_lines[p] = [l for idx, l in enumerate(ls) if idx not in drop_idx]

    # Header/footer removal
    n = len(pages_lines)
    hf_counts, hf_cands = Counter(), {}
    for p, ls in enumerate(pages_lines):
        h = sizes[p][1]
        seen = set()
        for k, l in enumerate(ls):
            if l["y0"] < 0.07 * h or l["y1"] > 0.93 * h:
                key = re.sub(r"\d+", "#", l["text"].lower()).strip()
                hf_cands[(p, k)] = key
                if key not in seen:
                    hf_counts[key] += 1
                    seen.add(key)
    thr = max(2, int(0.3 * n + 0.5))
    hf_skip = {pk for pk, key in hf_cands.items()
               if re.fullmatch(r"(page\s*)?[#ivxlc]+(\s*(/|of)\s*#)?", key, re.I) or (n >= 2 and hf_counts[key] >= thr)}

    raw_blocks = []
    for p, ls in enumerate(pages_lines):
        pw, _ = sizes[p]
        body_ls = [l for k, l in enumerate(ls) if (p, k) not in hf_skip]
        ordered, ncols = order_page(body_ls, pw, body_size)
        page_q[p]["columns"] = ncols
        cur = None
        for l in ordered:
            t = l["text"]
            low = re.sub(r"^[\d\.\sIVX]+", "", t.lower()).strip(" .:")
            is_banner = low in BANNER_WORDS or t.lower().startswith("doi:")
            is_head = (not is_banner and 3 <= len(t) <= 120 and (
                low in KNOWN_HEADINGS
                or (HEADING_RE.match(t) and (l["bold"] or (l["size"] or body_size) >= body_size * 1.12))
                or ((l["size"] or body_size) >= body_size * 1.25 and len(t.split()) <= 18 and not t.endswith("."))
            ))
            is_cap = is_caption_start(t)
            start_new = cur is None
            if cur is not None:
                prev = cur["_last"]
                lh = max(prev["y1"] - prev["y0"], body_size, 1.0)
                vgap = l["y0"] - prev["y1"]
                same_col = l.get("col") == prev.get("col")
                sz_l, sz_p = (l["size"] or body_size), (prev["size"] or body_size)
                size_jump = abs(sz_l - sz_p) > max(1.0, 0.12 * body_size)
                prev_end = bool(re.search(r"[\.\?!:。？！：]$", prev["text"]))
                prev_short = (prev["x1"] < cur["x1"] - 0.16 * max(cur["x1"] - cur["x0"], 1.0)) and prev_end
                same_title = (p == 0 and cur["_is_head"] and is_head and sz_l >= body_size * 1.25
                              and not size_jump and same_col and 0 <= vgap <= 1.2 * lh and not prev_end)
                if not same_title and (not same_col or vgap > 0.85 * lh or vgap < -0.5 * lh or size_jump or is_head or is_cap or cur["_is_head"] or prev_short):
                    start_new = True
            if start_new:
                if cur is not None:
                    raw_blocks.append(cur)
                cur = {"page": p + 1, "x0": l["x0"], "y0": l["y0"], "x1": l["x1"], "y1": l["y1"], "text": t,
                       "size": l["size"] or body_size, "col": l.get("col", 0), "src": l["src"],
                       "_last": l, "_is_head": is_head, "_is_cap": is_cap}
            else:
                cur["text"] = join_lines(cur["text"], t)
                cur["x0"] = min(cur["x0"], l["x0"]); cur["x1"] = max(cur["x1"], l["x1"]); cur["y1"] = max(cur["y1"], l["y1"])
                cur["_last"] = l
        if cur is not None:
            raw_blocks.append(cur)

    fig_y_bands, fig_pages = defaultdict(list), set()
    for b in raw_blocks:
        ts = b["text"].strip()
        if b["_is_cap"] and re.match(r"^\s*(Fig|FIG|Figure|FIGURE|图|Scheme|Chart|Extended Data Fig)", ts):
            fig_pages.add(b["page"])
            fig_y_bands[b["page"]].append((0.0, b["y0"]))
    auto_ref_idx = None
    for bi, b in enumerate(raw_blocks):
        if b["page"] >= max(2, int(n * 0.55)) and re.match(r"^(?:\[1\]|1\.)(?:\s|$)", b["text"].strip()):
            win = raw_blocks[bi:min(len(raw_blocks), bi + 16)]
            if (sum(1 for x in win if re.match(r"^(?:\[\d{1,3}\]|\d{1,3}\.)(?:\s|$)", x["text"].strip())) >= 3
                    and sum(1 for x in win if re.search(r"\b(?:19|20)\d{2}\b", x["text"])) >= 3):
                auto_ref_idx = bi
                break

    pre, per_page, in_refs = [], Counter(), False
    for bi, b in enumerate(raw_blocks):
        per_page[b["page"]] += 1
        anchor = f"p{b['page']}-b{per_page[b['page']]}"
        t = b["text"].strip()
        low = re.sub(r"^[\d\.\sIVX]+", "", t.lower()).strip(" .:")
        if auto_ref_idx is not None and bi == auto_ref_idx:
            in_refs = True
        in_fig = any(y0 <= b["y1"] <= y1 for (y0, y1) in fig_y_bands.get(b["page"], []))
        is_viz_or_math = bool(re.match(r"^(?:Input-Input\s+Layer\d+|Layer\s*\d+|[\d\.\s·×\*\{\}\^eE+\-]+)$", t, re.I) or "10^{" in t)
        if low in BANNER_WORDS or t.lower().startswith("doi:") or (len(t) <= 60 and URL_HEADER_RE.match(t)):
            typ = "figure_label"
        elif is_viz_or_math:
            typ = "figure_label"
        elif low in KNOWN_HEADINGS or b["_is_head"] or (in_refs and t.isupper() and 2 <= len(t.split()) <= 5 and b["size"] >= body_size + 0.5):
            typ = "heading"
            if low in REF_HEADINGS:
                in_refs = True
            elif in_refs:
                in_refs = False
        elif b["_is_cap"]:
            typ = classify_caption_block(t)
        elif not in_refs and (
            (len(t) <= 2 and re.fullmatch(r"[A-Za-z0-9\+\-–%]+", t))
            or AXIS_TICK_RE.match(t)
            or (b["page"] in fig_pages and (
                (b["size"] < body_size * 0.80 and len(t) <= 80 and not re.search(r"[\.\?!。？！]$", t))
                or (in_fig and len(t) <= 45 and not re.search(r"[\.\?!。？！]$", t))
                or (len(t) <= 22 and not re.search(r"[\.\?!:。？！：]$", t))
                or (GENOTYPE_RE.search(t) and len(t) <= 45 and not re.search(r"[\.\?!。？！]$", t))
            ))
            or (len(t) <= 20 and b["size"] < body_size * 0.88 and not re.search(r"[\.\?!:。？！：]$", t))
        ):
            typ = "figure_label"
        elif in_refs:
            typ = "reference"
        else:
            typ = "paragraph"
        pre.append({"anchor": anchor, "page": b["page"],
                    "bbox": [round(b["x0"], 1), round(b["y0"], 1), round(b["x1"], 1), round(b["y1"], 1)],
                    "size": b["size"], "type": typ, "source_origin": b["src"], "text": t})

    blocks = []
    for s in pre:
        if (blocks and s["type"] == "heading" and blocks[-1]["type"] == "heading"
                and s["page"] == blocks[-1]["page"] and abs(s["size"] - blocks[-1]["size"]) <= 0.8
                and not re.search(r"[\.\?!。？！]$", blocks[-1]["text"])):
            low_s = re.sub(r"^[\d\.\sIVX]+", "", s["text"].lower()).strip(" .:")
            vgap = s["bbox"][1] - blocks[-1]["bbox"][3]
            if low_s not in KNOWN_HEADINGS and -4 <= vgap <= 1.6 * max(s["size"], 10.0):
                blocks[-1]["text"] = blocks[-1]["text"].rstrip() + " " + s["text"].lstrip()
                blocks[-1]["bbox"] = [min(blocks[-1]["bbox"][0], s["bbox"][0]), min(blocks[-1]["bbox"][1], s["bbox"][1]),
                                      max(blocks[-1]["bbox"][2], s["bbox"][2]), max(blocks[-1]["bbox"][3], s["bbox"][3])]
                continue
        if (blocks and blocks[-1]["type"] == "figure_label"
                and CAPTION_RE.match(blocks[-1]["text"]) and len(blocks[-1]["text"]) <= 14
                and s["type"] == "paragraph" and s["page"] == blocks[-1]["page"]):
            vgap = s["bbox"][1] - blocks[-1]["bbox"][3]
            if -6 <= vgap <= 28 and len(s["text"]) >= 30:
                lbl = blocks[-1]
                if (len(blocks) >= 2 and blocks[-2]["type"] == "paragraph"
                        and blocks[-2]["page"] == lbl["page"]
                        and not re.search(r"[\.\?!。？！]$", blocks[-2]["text"])
                        and -24 <= (lbl["bbox"][1] - blocks[-2]["bbox"][3]) <= 28):
                    p2 = blocks[-2]
                    comb = lbl["text"].rstrip() + " " + p2["text"].rstrip() + " " + s["text"].lstrip()
                    p2["type"] = classify_caption_block(comb)
                    p2["text"] = comb
                    p2["bbox"] = [min(p2["bbox"][0], lbl["bbox"][0], s["bbox"][0]),
                                  min(p2["bbox"][1], lbl["bbox"][1], s["bbox"][1]),
                                  max(p2["bbox"][2], lbl["bbox"][2], s["bbox"][2]),
                                  max(p2["bbox"][3], lbl["bbox"][3], s["bbox"][3])]
                    blocks.pop()
                    continue
                comb = lbl["text"].rstrip() + " " + s["text"].lstrip()
                lbl["type"] = classify_caption_block(comb)
                lbl["text"] = comb
                lbl["bbox"] = [min(lbl["bbox"][0], s["bbox"][0]), min(lbl["bbox"][1], s["bbox"][1]),
                               max(lbl["bbox"][2], s["bbox"][2]), max(lbl["bbox"][3], s["bbox"][3])]
                continue
        blocks.append(s)

    cur_sec = None
    for b in blocks:
        if b["type"] == "heading":
            cur_sec = b["text"]
        elif b["type"] == "reference":
            cur_low = re.sub(r"^[\d\.\sIVX]+", "", (cur_sec or "").lower()).strip(" .:")
            if cur_low not in REF_HEADINGS:
                cur_sec = "References"
        b["section"] = cur_sec
        b.pop("size", None)

    raw_front = " ".join(l["text"] for ls in pages_lines[:2] for l in ls)
    prov = extract_provenance_meta(path, pdf_meta, blocks, raw_front_text=raw_front)
    meta = {"source": os.path.abspath(path), "format": "pdf", "backend": backend, "pages": n,
            "body_font_size": body_size, "provenance": prov}
    return build_payload(meta, blocks, {"pages": page_q, "warnings": warnings}), (0 if blocks else 4)


def extract_text_or_md(path: str):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        import zipfile
        import xml.etree.ElementTree as ET
        try:
            with zipfile.ZipFile(path) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            paras = []
            for p in root.findall(".//w:p", ns):
                txt = "".join(t.text or "" for t in p.findall(".//w:t", ns)).strip()
                if txt:
                    pstyle = p.find("./w:pPr/w:pStyle", ns)
                    sval = (pstyle.attrib.get(f"{{{ns['w']}}}val", "") if pstyle is not None else "").lower()
                    if "heading" in sval or "title" in sval:
                        paras.append(f"# {txt}")
                    else:
                        paras.append(txt)
            raw = "\n\n".join(paras)
        except Exception as e:
            return {"fatal": "docx_error", "message": str(e)}, 2
    else:
        raw = open(path, encoding="utf-8", errors="replace").read()
    if ext in (".html", ".htm"):
        raw = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", raw, flags=re.I)
        raw = re.sub(r"</?(?:h[1-6]|p|div|li|tr|br)[^>]*>", "\n\n", raw, flags=re.I)
        raw = re.sub(r"<[^>]+>", " ", raw)
    elif ext in (".csv", ".tsv"):
        import csv
        delim = "\t" if ext == ".tsv" else ","
        try:
            with open(path, encoding="utf-8", errors="replace", newline="") as cf:
                rows = list(csv.reader(cf, delimiter=delim))
            if rows:
                hdr = [h.strip() for h in rows[0]]
                lines_out = [f"# Table: {os.path.basename(path)}"]
                for ri, r in enumerate(rows[1:], 1):
                    if not any(c.strip() for c in r):
                        continue
                    pairs = [f"{hdr[ci] if ci < len(hdr) and hdr[ci] else f'col{ci+1}'}={val.strip()}"
                             for ci, val in enumerate(r) if val.strip()]
                    if pairs:
                        lines_out.append(f"Row {ri}: " + "; ".join(pairs) + ".")
                raw = "\n\n".join(lines_out)
        except Exception:
            pass
    elif ext == ".json":
        try:
            jd = json.loads(raw)
            if isinstance(jd, dict):
                parts = [str(jd[k]) for k in ("title", "abstract", "text", "body", "content") if jd.get(k)]
                if isinstance(jd.get("sections"), list):
                    for sec in jd["sections"]:
                        if isinstance(sec, dict):
                            parts.append(f"# {sec.get('title') or sec.get('heading') or 'Section'}\n\n{sec.get('text') or sec.get('content') or ''}")
                if parts:
                    raw = "\n\n".join(parts)
        except Exception:
            pass
    blocks, cur_sec, in_refs, buf = [], None, False, []

    def flush():
        if not buf:
            return
        t = " ".join(buf).strip()
        buf.clear()
        if not t:
            return
        typ = classify_caption_block(t) if is_caption_start(t) else ("reference" if in_refs else "paragraph")
        blocks.append({"anchor": f"p1-b{len(blocks)+1}", "page": 1, "bbox": None, "type": typ,
                       "section": cur_sec, "source_origin": "text", "text": t})

    for ln in raw.splitlines():
        s = ln.strip()
        if not s:
            flush()
            continue
        m = re.match(r"^(#{1,6})\s+(.+)$", s)
        low_s = re.sub(r"^[\d\.\sIVXLC]+", "", s.lower()).strip(" .:")
        is_plain_head = (
            not m and not buf and 3 <= len(s) <= 100 and not re.search(r"[\.\?!。？！]$", s)
            and (low_s in KNOWN_HEADINGS or (HEADING_RE.match(s) and len(s.split()) <= 12))
        )
        if m or is_plain_head:
            flush()
            ht = m.group(2).strip() if m else s
            cur_sec = ht
            low = re.sub(r"^[\d\.\sIVXLC]+", "", ht.lower()).strip(" .:")
            in_refs = low in REF_HEADINGS
            blocks.append({"anchor": f"p1-b{len(blocks)+1}", "page": 1, "bbox": None, "type": "heading",
                           "section": cur_sec, "source_origin": "text", "text": ht})
        else:
            buf.append(s)
    flush()
    prov = extract_provenance_meta(path, {}, blocks)
    meta = {"source": os.path.abspath(path), "format": os.path.splitext(path)[1].lstrip(".") or "txt",
            "backend": "text", "pages": 1, "provenance": prov}
    quality = {"pages": [{"page": 1, "chars": len(raw.replace(" ", "")), "ocr": False}], "warnings": []}
    return build_payload(meta, blocks, quality), (0 if blocks else 4)


CLAIM_CUE_RE = re.compile(
    r"\b(?:inhibit[sd]?|induce[sd]?|increase[sd]?|decrease[sd]?|reduce[sd]?|promote[sd]?|suppress(?:es|ed)?|"
    r"activate[sd]?|bind[s]?|recruit[sd]?|require[sd]?|essential|outperform[sd]?|improve[sd]?|"
    r"significant(?:ly)?|p\s*[<≤=]\s*0\.\d+|fold|%|did\s+not|fail(?:s|ed)?\s+to|demonstrate[sd]?|reveal[sd]?)\b", re.I)


def write_reading_digest(data: dict, out_path: str):
    prov = data["meta"].get("provenance") or {}
    lines = [
        f"# Source Reading Digest — {prov.get('title') or prov.get('source_file')}",
        "",
        "## 1. Provenance Metadata",
        f"- **Title**: {prov.get('title')}",
        f"- **Authors**: {', '.join(prov['authors']) if prov.get('authors') else 'not_reported'}",
        f"- **Year**: {prov.get('year')} ({prov.get('year_source', 'not_reported')})",
        f"- **DOI**: {prov.get('doi') or 'not_reported'}",
        f"- **Pages / Blocks**: {data['meta'].get('pages')} pages / {data['meta'].get('total_blocks')} blocks",
        "",
        "## 2. Section Map (use `ingest_source.py section` with `--start-anchor` to read full sections)",
    ]
    for s in data.get("sections", []):
        lines.append(f"- **{s['sec_id']}** `{s['anchor']}` (p.{s['page_start']}–{s['page_end']}, {s['n_blocks']} blocks, {s['chars']} chars): {s['title']}")

    lines.extend(["", "## 3. High-Signal Candidate Claim Blocks (Top 35 Anchor Previews)"])
    scored = []
    for b in data.get("blocks", []):
        if b["type"] not in ("paragraph", "caption"):
            continue
        sec_low = (b.get("section") or "").lower()
        if any(x in sec_low for x in ("reference", "acknowledg", "author contribution", "competing")):
            continue
        txt = b["text"]
        if len(txt) < 45:
            continue
        hits = len(CLAIM_CUE_RE.findall(txt))
        if hits > 0:
            bonus = 3 if any(x in sec_low for x in ("abstract", "result", "discussion", "conclusion")) else 0
            scored.append((hits + bonus, b))
    scored.sort(key=lambda x: (-x[0], x[1]["page"]))
    seen_anc = set()
    for _, b in sorted(scored[:35], key=lambda x: (x[1]["page"], int(x[1]["anchor"].split("-b")[-1]))):
        if b["anchor"] in seen_anc:
            continue
        seen_anc.add(b["anchor"])
        lines.append(f"- `{b['anchor']}` (p.{b['page']}, {b.get('section') or 'Front'}): {b['text'][:280]}{'...' if len(b['text']) > 280 else ''}")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def write_candidates_md(data: dict, out_path: str, limit: int = 120, scaffold_path: str | None = None) -> int:
    """Emit sentence-level verbatim candidate claims with exact anchor/page/section/numbers and optional JSON scaffold."""
    lines = [
        "# Sentence-Level Candidate Claims (`CAND0001..`)",
        "",
        "> Each candidate below preserves the exact `[pN-bM]` anchor, page, section, and verbatim sentence from `source.json`.",
        "",
    ]
    cands = []
    for b in data.get("blocks", []):
        if b["type"] not in ("paragraph", "caption"):
            continue
        sec_low = (b.get("section") or "").lower()
        if any(x in sec_low for x in ("reference", "acknowledg", "author contribution", "competing")):
            continue
        cleaned = re.sub(
            r"\b(?:Fig|Figs|Figure|Tab|Table|Eq|Ref|Sec|No|Vol|pp|et al|vs|e\.g|i\.e|ca|approx|Dr|Prof)\.\s*\d*",
            lambda m: m.group(0).replace(".", "\x00"), b["text"], flags=re.I,
        )
        cleaned = re.sub(r"(\d)\.(\d)", "\\1\x01\\2", cleaned)
        raw_sents = re.split(r"(?<=[。！？!?])\s*|(?<=\.)\s+(?=[A-Z0-9\u4e00-\u9fff\"'(])", cleaned)
        for rs in raw_sents:
            sent = rs.replace("\x00", ".").replace("\x01", ".").strip()
            min_len = 12 if re.search(r"[\u4e00-\u9fff]", sent) else 28
            if len(sent) < min_len or len(sent) > 520:
                continue
            hits = len(CLAIM_CUE_RE.findall(sent))
            nums = re.findall(r"[-+]?\d+(?:\.\d+)?%?", sent)
            if hits > 0 or nums or any(x in sec_low for x in ("abstract", "result", "conclusion")):
                bonus = 3 if any(x in sec_low for x in ("abstract", "result", "conclusion")) else 0
                cands.append((hits + min(2, len(nums)) + bonus, b["page"], int(b["anchor"].split("-b")[-1]), b["anchor"], b.get("section") or "Front", nums[:6], sent))
    cands.sort(key=lambda x: (-x[0], x[1], x[2]))
    # Section-balanced quota so Abstract/Discussion/Conclusion/Methods are represented alongside Results
    by_sec: dict[str, list] = {}
    for c in cands:
        by_sec.setdefault(c[4], []).append(c)
    picked, seen_s = [], set()
    # First pass: up to 12 top-scoring candidates per section
    for sec_list in by_sec.values():
        for c in sec_list[:12]:
            key = (c[3], c[6])
            if key not in seen_s and len(picked) < limit:
                picked.append(c)
                seen_s.add(key)
    # Second pass: fill remaining quota up to limit by global score
    for c in cands:
        if len(picked) >= limit:
            break
        key = (c[3], c[6])
        if key not in seen_s:
            picked.append(c)
            seen_s.add(key)
    chosen = sorted(picked, key=lambda x: (x[1], x[2]))
    for idx, (_, pg, _, anc, sec, nums, sent) in enumerate(chosen, 1):
        num_str = f" | nums={','.join(nums)}" if nums else ""
        lines.append(f"- **CAND{idx:04d}** `{anc}` (p.{pg}, {sec}{num_str}): {sent}")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    if scaffold_path:
        scaffold_items = []
        for idx, (_, pg, _, anc, sec, nums, sent) in enumerate(chosen[:40], 1):
            low_s = sent.lower()
            ev_t = (
                "negative_or_null_observation"
                if re.search(r"\b(?:not|no|never|without|fail(?:s|ed)?\s+to|unaffected|unchanged)\b", low_s)
                else ("quantitative_measurement" if nums else "direct_evidence")
            )
            scaffold_items.append({
                "np_id": f"NP{idx:03d}",
                "section": sec,
                "evidence": [{"anchor": anc, "page": pg, "evidence_type": ev_t, "quote": sent}],
            })
        json.dump({"provenance": data["meta"].get("provenance"), "candidates": scaffold_items},
                  open(scaffold_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return len(chosen)


def cmd_inspect(input_dir: str, out_path: str | None):
    INSTRUCTION_NAMES = {"case.json", "task.md", "instruction.md", "target-fields.json", "claims-to-verify.json", "config.json"}
    info = {
        "input_dir": os.path.abspath(input_dir),
        "material_files": [],
        "instruction_files": [],
        "recommended_material": None,
        "contract_keys": [],
        "case": None,
        "task_md_preview": None,
    }
    if os.path.isdir(input_dir):
        for dp, _, fns in os.walk(input_dir):
            for fn in sorted(fns):
                fp = os.path.join(dp, fn)
                rel = os.path.relpath(fp, input_dir)
                entry = {"path": fp, "rel": rel, "bytes": os.path.getsize(fp)}
                if fn.lower() in INSTRUCTION_NAMES or "contract" in fn.lower():
                    info["instruction_files"].append(entry)
                else:
                    info["material_files"].append(entry)
        # Prefer PDF > DOCX > MD > HTML > TXT > CSV/TSV > JSON among material_files
        prio = {".pdf": 0, ".docx": 1, ".md": 2, ".html": 3, ".htm": 3, ".txt": 4, ".csv": 4, ".tsv": 4, ".json": 5}
        if info["material_files"]:
            ordered_mats = sorted(info["material_files"], key=lambda x: (prio.get(os.path.splitext(x["path"])[1].lower(), 9), -x["bytes"]))
            info["recommended_material"] = ordered_mats[0]["path"]
            info["all_materials"] = [m["path"] for m in ordered_mats]
            info["multi_material"] = len(ordered_mats) > 1
        cp = os.path.join(input_dir, "case.json")
        if not os.path.exists(cp):
            cp = next((f["path"] for f in info["instruction_files"] if os.path.basename(f["path"]).lower() == "case.json"), "")
        if cp and os.path.exists(cp):
            try:
                c = json.load(open(cp, encoding="utf-8"))
                info["case"] = c
                if c.get("coverage"):
                    info["coverage"] = c["coverage"]
                explicit_src = c.get("input_file") or (c.get("source", {}).get("file") if isinstance(c.get("source"), dict) else None)
                if isinstance(explicit_src, str) and explicit_src.strip():
                    cand_p = explicit_src if os.path.isabs(explicit_src) else os.path.join(input_dir, os.path.basename(explicit_src))
                    if os.path.exists(cand_p):
                        info["recommended_material"] = cand_p
                oc = c.get("output_contract")
                if isinstance(oc, dict):
                    info["contract_keys"] = list((oc.get("properties") or oc.get("fields") or oc).keys())
                elif isinstance(oc, list):
                    info["contract_keys"] = [x.get("name") or x.get("field") or x for x in oc]
                # Fallback: if no separate material file exists and case.json itself embeds text/document/sections
                if not info["recommended_material"] and any(c.get(k) for k in ("text", "content", "paper", "document", "abstract", "passage", "source_text", "sections")):
                    info["recommended_material"] = cp
                    info["inline_case_material"] = True
            except Exception as e:
                info["case_error"] = str(e)
        tp = os.path.join(input_dir, "task.md")
        if os.path.exists(tp):
            info["task_md_preview"] = open(tp, encoding="utf-8", errors="replace").read()[:3000]
    info["files"] = info["material_files"] + info["instruction_files"]
    if not info["files"]:
        info["fatal"] = "no_material"
        info["message"] = f"No files found in input directory: {info['input_dir']}"
    if out_path:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        json.dump(info, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 4 if not info["files"] else 0


def build_payload(meta: dict, blocks: list[dict], quality: dict) -> dict:
    sections = []
    idx_heads = [i for i, b in enumerate(blocks) if b["type"] == "heading"]
    for hi, bi in enumerate(idx_heads):
        end = (idx_heads[hi + 1] - 1) if hi + 1 < len(idx_heads) else (len(blocks) - 1)
        sub = [b for b in blocks[bi:end + 1] if b["type"] != "figure_label"]
        sections.append({
            "sec_id": f"SEC{hi+1:02d}", "title": blocks[bi]["text"], "anchor": blocks[bi]["anchor"],
            "page_start": blocks[bi]["page"], "page_end": blocks[end]["page"],
            "n_blocks": len(sub), "chars": sum(len(b["text"]) for b in sub),
        })
    captions = [{"anchor": b["anchor"], "page": b["page"], "section": b.get("section"), "text": b["text"][:240]}
                for b in blocks if b["type"] == "caption"]
    refs_cnt = sum(1 for b in blocks if b["type"] == "reference")
    prov = meta.get("provenance") or {}
    doc_struct = {
        "title": prov.get("title"),
        "authors": prov.get("authors"),
        "year": prov.get("year"),
        "doi": prov.get("doi"),
        "pages": meta.get("pages"),
        "sections": sections,
        "captions": captions,
        "references_count": refs_cnt,
        "located_blocks_count": sum(1 for b in blocks if b["type"] != "figure_label"),
    }
    meta["total_blocks"] = len(blocks)
    meta["sections"] = len(sections)
    return {
        "schema": "weekly-skill.nanopub_source/2",
        "meta": meta,
        "document_structure": doc_struct,
        "sections": sections,
        "captions": captions,
        "blocks": blocks,
        "quality": quality,
    }


def cmd_section(outline: dict, name: str, max_chars: int, start_anchor: str | None = None, offset: int = 0):
    nl = name.lower()
    matched = [b for b in outline.get("blocks", []) if b.get("type") != "figure_label" and nl in (b.get("section") or "").lower()]
    total_blocks = len(matched)
    total_chars = sum(len(b.get("text", "")) for b in matched)
    start_idx = max(0, offset)
    if start_anchor:
        pos = next((i for i, b in enumerate(matched) if b.get("anchor") == start_anchor), None)
        if pos is None:
            print(json.dumps({"error": f"start_anchor '{start_anchor}' not found in '{name}'"}))
            return 2
        start_idx = pos
    out, returned_chars = [], 0
    for b in matched[start_idx:]:
        tlen = len(b.get("text", ""))
        if returned_chars + tlen > max_chars and out:
            break
        out.append({"anchor": b["anchor"], "page": b["page"], "type": b["type"], "section": b["section"], "text": b["text"]})
        returned_chars += tlen
    next_idx = start_idx + len(out)
    truncated = next_idx < total_blocks
    print(json.dumps({
        "query_section": name, "total_blocks": total_blocks, "total_chars": total_chars,
        "start_index": start_idx, "returned_blocks": len(out), "returned_chars": returned_chars,
        "truncated": truncated, "next_anchor": matched[next_idx]["anchor"] if truncated else None, "blocks": out,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_search(outline: dict, q: str, is_regex: bool, btype: str | None, page: int | None, limit: int):
    pat = re.compile(q, re.I) if is_regex else None
    ql = q.lower()
    hits = []
    for b in outline.get("blocks", []):
        if b.get("type") == "figure_label" or (btype and b.get("type") != btype) or (page and b.get("page") != page):
            continue
        txt = b.get("text", "")
        m = pat.search(txt) if pat else None
        pos = m.start() if m else txt.lower().find(ql)
        if pos != -1:
            lo = max(0, pos - 180)
            hi = min(len(txt), pos + 180)
            snip = ("..." if lo > 0 else "") + txt[lo:hi] + ("..." if hi < len(txt) else "")
            hits.append({"anchor": b["anchor"], "page": b["page"], "type": b["type"], "section": b.get("section"), "snippet": snip})
            if len(hits) >= limit:
                break
    print(json.dumps({"query": q, "count": len(hits), "hits": hits}, ensure_ascii=False, indent=2))
    return 0


def cmd_get(outline: dict, anchors: list[str], window: int):
    blocks = outline.get("blocks", [])
    idx = {b["anchor"]: i for i, b in enumerate(blocks)}
    out = []
    for a in anchors:
        if a not in idx:
            out.append({"anchor": a, "found": False})
            continue
        i = idx[a]
        lo, hi = max(0, i - window), min(len(blocks), i + window + 1)
        out.append({"anchor": a, "found": True, "block": blocks[i],
                    "context": [{"anchor": b["anchor"], "page": b["page"], "type": b["type"], "text": b["text"]} for b in blocks[lo:hi] if b["anchor"] != a]})
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("inspect")
    pi.add_argument("--input-dir", default="/input")
    pi.add_argument("--out", default=None)

    pp = sub.add_parser("parse")
    pp.add_argument("input_files", nargs="*")
    pp.add_argument("--out", default="work/source")
    pp.add_argument("--ocr", default="auto", choices=["auto", "off", "force"])
    pp.add_argument("--lang", default="eng")
    pp.add_argument("--max-pages", type=int, default=None)
    pp.add_argument("--probe", action="store_true")

    ps = sub.add_parser("section")
    ps.add_argument("outline"); ps.add_argument("--name", required=True)
    ps.add_argument("--max-chars", type=int, default=6000)
    ps.add_argument("--start-anchor", default=None); ps.add_argument("--offset", type=int, default=0)

    pq = sub.add_parser("search")
    pq.add_argument("outline"); pq.add_argument("--q", required=True)
    pq.add_argument("--regex", action="store_true"); pq.add_argument("--type", dest="btype", default=None)
    pq.add_argument("--page", type=int, default=None); pq.add_argument("--limit", type=int, default=15)

    pg = sub.add_parser("get")
    pg.add_argument("outline"); pg.add_argument("anchors", nargs="+"); pg.add_argument("--window", type=int, default=1)

    a = ap.parse_args(argv)
    if a.cmd == "inspect":
        return cmd_inspect(a.input_dir, a.out)
    if a.cmd == "parse":
        if a.probe or not a.input_files:
            print(json.dumps(probe(), ensure_ascii=False, indent=2))
            return 0
        for fp in a.input_files:
            if not os.path.exists(fp):
                print(json.dumps({"fatal": "not_found", "path": fp}))
                return 2
        t0 = time.time()
        os.makedirs(a.out, exist_ok=True)
        parsed_parts = []
        overall_code = 0
        for fidx, fp in enumerate(a.input_files, 1):
            ext = os.path.splitext(fp)[1].lower()
            d_i, c_i = extract_pdf(fp, a.out, a.ocr, a.lang, a.max_pages) if ext == ".pdf" else extract_text_or_md(fp)
            if d_i is None or "fatal" in d_i:
                if fidx == 1:
                    payload = d_i or {"fatal": "extract_failed", "message": "no data returned"}
                    json.dump(payload, open(os.path.join(a.out, "quality.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                    print(json.dumps(payload, ensure_ascii=False))
                    return c_i if isinstance(c_i, int) and c_i != 0 else 2
                continue
            if c_i != 0 and overall_code == 0:
                overall_code = c_i
            parsed_parts.append((fidx, fp, d_i))
        data = parsed_parts[0][2]
        code = overall_code
        if len(parsed_parts) > 1:
            extra_sources = []
            for fidx, fp, d_i in parsed_parts[1:]:
                bn = os.path.basename(fp)
                extra_sources.append({"file": bn, "sha256_16": d_i["meta"].get("provenance", {}).get("source_sha256_16"), "blocks": len(d_i.get("blocks", []))})
                for b in d_i.get("blocks", []):
                    nb = dict(b)
                    nb["anchor"] = f"f{fidx}-{b['anchor']}"
                    nb["source_file"] = bn
                    data["blocks"].append(nb)
                for s in d_i.get("sections", []):
                    ns = dict(s)
                    ns["sec_id"] = f"F{fidx}_{s['sec_id']}"
                    ns["anchor"] = f"f{fidx}-{s['anchor']}"
                    ns["title"] = f"[{bn}] {s['title']}"
                    data["sections"].append(ns)
            data["meta"]["additional_sources"] = extra_sources
        elapsed_s = round(time.time() - t0, 2)
        json.dump(data, open(os.path.join(a.out, "source.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        json.dump({"meta": {**data["meta"], "elapsed_s": elapsed_s}, **data["quality"],
                   "counts": dict(Counter(b["type"] for b in data["blocks"]))},
                  open(os.path.join(a.out, "quality.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        write_reading_digest(data, os.path.join(a.out, "reading_digest.md"))
        n_cands = write_candidates_md(
            data, os.path.join(a.out, "candidates.md"),
            scaffold_path=os.path.join(a.out, "candidates_scaffold.json"),
        )
        print(json.dumps({
            "out": os.path.abspath(a.out), "pages": data["meta"]["pages"], "sections": len(data["sections"]),
            "blocks": len(data["blocks"]), "candidates": n_cands, "provenance": data["meta"]["provenance"],
            "warnings": [w["code"] for w in data["quality"]["warnings"]], "elapsed_s": elapsed_s,
        }, ensure_ascii=False, indent=2))
        return code

    if not os.path.exists(a.outline):
        print(json.dumps({"error": f"source.json not found: {a.outline}"}))
        return 2
    outline = json.load(open(a.outline, encoding="utf-8"))
    if a.cmd == "section":
        return cmd_section(outline, a.name, a.max_chars, a.start_anchor, a.offset)
    if a.cmd == "search":
        return cmd_search(outline, a.q, a.regex, a.btype, a.page, a.limit)
    if a.cmd == "get":
        return cmd_get(outline, a.anchors, a.window)
    return 0


if __name__ == "__main__":
    sys.exit(main())
