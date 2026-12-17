"""Evidence sources: openFDA drug labels and PubMed (E-utilities). Pure retrieval, no LLM."""
from __future__ import annotations

import os
import re
import threading
import time
import xml.etree.ElementTree as ET

import requests
from tenacity import retry, stop_after_attempt, wait_exponential

from signalscout.agent.cache import cached

LABEL_URL = "https://api.fda.gov/drug/label.json"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
LABEL_SECTIONS = ["boxed_warning", "warnings_and_cautions", "warnings", "adverse_reactions",
                  "contraindications"]


class _Bucket:
    def __init__(self, rps: float):
        self.i, self.lock, self.next = 1 / rps, threading.Lock(), time.monotonic()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            if self.next > now:
                time.sleep(self.next - now)
            self.next = max(now, self.next) + self.i


_ncbi = _Bucket(9 if os.environ.get("NCBI_API_KEY") else 2.5)
_fda = _Bucket(4)


@retry(stop=stop_after_attempt(4), wait=wait_exponential(min=1, max=20))
def _get(url: str, bucket: _Bucket, **params) -> requests.Response:
    bucket.wait()
    r = requests.get(url, params=params, timeout=30)
    if r.status_code in (400, 404):   # openFDA: 404 = no matches, 400 = unsupported query
        return r
    r.raise_for_status()
    return r


# ---------------------------------------------------------------- openFDA labels
def fetch_label(ingredient: str) -> dict | None:
    """Most recent SPL label for an ingredient. Returns set_id, effective_time and sections."""
    def go():
        parts = [p.strip().replace('"', "") for p in ingredient.split(";") if p.strip()]
        if len(parts) == 1:
            search = (f'openfda.substance_name.exact:"{parts[0]}" OR '
                      f'openfda.generic_name.exact:"{parts[0]}"')
        else:   # combination product: every ingredient must be on the label
            search = " AND ".join(f'openfda.substance_name:"{p}"' for p in parts)
        params = {"search": search, "sort": "effective_time:desc", "limit": 1}
        if key := os.environ.get("OPENFDA_API_KEY"):
            params["api_key"] = key
        r = _get(LABEL_URL, _fda, **params)
        if r.status_code in (400, 404) or not r.json().get("results"):
            return None
        res = r.json()["results"][0]
        return {"set_id": res.get("set_id"), "effective_time": res.get("effective_time"),
                "brand": (res.get("openfda", {}).get("brand_name") or [None])[0],
                "sections": {s: " ".join(res[s]) for s in LABEL_SECTIONS if s in res}}
    return cached("label", {"ingredient": ingredient, "v": 1}, go)


def label_chunks(label: dict, size: int = 600) -> list[dict]:
    """Sentence-ish chunks per section, so the LLM sees small, quotable passages."""
    out = []
    for sec, text in label["sections"].items():
        sents = re.split(r"(?<=[.;])\s+", re.sub(r"\s+", " ", text))
        buf = ""
        for s in sents:
            if len(buf) + len(s) > size and buf:
                out.append({"section": sec, "text": buf.strip()})
                buf = ""
            buf += s + " "
        if buf.strip():
            out.append({"section": sec, "text": buf.strip()})
    return out


# ---------------------------------------------------------------- PubMed
def _ncbi_params(**p):
    if key := os.environ.get("NCBI_API_KEY"):
        p["api_key"] = key
    p["tool"] = "signalscout"
    return p


def pubmed_search(query: str, retmax: int = 20) -> list[str]:
    def go():
        r = _get(f"{EUTILS}/esearch.fcgi", _ncbi,
                 **_ncbi_params(db="pubmed", term=query, retmax=retmax, sort="relevance",
                                retmode="json"))
        return r.json()["esearchresult"].get("idlist", [])
    return cached("pubmed_search", {"q": query, "n": retmax}, go)


def pubmed_fetch(pmids: list[str]) -> list[dict]:
    if not pmids:
        return []

    def go():
        r = _get(f"{EUTILS}/efetch.fcgi", _ncbi,
                 **_ncbi_params(db="pubmed", id=",".join(pmids), retmode="xml"))
        root = ET.fromstring(r.content)
        out = []
        for art in root.findall(".//PubmedArticle"):
            pmid = art.findtext(".//PMID")
            title = "".join(art.find(".//ArticleTitle").itertext()) if art.find(".//ArticleTitle") is not None else ""
            abstract = " ".join("".join(t.itertext()) for t in art.findall(".//Abstract/AbstractText"))
            year = art.findtext(".//PubDate/Year") or art.findtext(".//PubDate/MedlineDate") or ""
            pubtypes = [p.text for p in art.findall(".//PublicationType")]
            out.append({"pmid": pmid, "title": title, "abstract": abstract, "year": year[:4],
                        "pub_types": pubtypes})
        return out
    return cached("pubmed_fetch", {"ids": sorted(pmids)}, go)


def literature_queries(drug: str, pt: str, brand: str | None = None) -> list[str]:
    """Primary query from the design doc, then progressively broader fallbacks."""
    d = drug.split(";")[0].strip().lower()
    p = pt.lower()
    qs = [(f'"{d}"[tiab] AND ("{p}"[tiab] OR "{p}"[MeSH Terms]) AND '
          f'(adverse OR toxicity OR "case report")'),
          f'"{d}"[tiab] AND "{p}"[tiab]']
    if brand:
        qs.append(f'("{d}"[tiab] OR "{brand.lower()}"[tiab]) AND {p.split()[0]}[tiab]')
    return qs
