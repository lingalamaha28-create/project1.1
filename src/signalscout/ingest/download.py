"""Download FAERS/AEMS quarterly ASCII ZIPs with retries, checksums and a manifest."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import re
import zipfile
from pathlib import Path

import requests
from tenacity import retry, stop_after_attempt, wait_exponential

from signalscout.config import data_dir, get_logger, settings

log = get_logger(__name__)
ZIP_RE = re.compile(r'href="([^"]*faers_ascii_(\d{4}[qQ]\d)\.zip)"')


def quarter_links(index_url: str) -> dict[str, str]:
    """Map '2026Q3' -> ZIP URL from the FDA quarterly data files page."""
    html = requests.get(index_url, timeout=60).text
    return {q.upper(): url for url, q in ZIP_RE.findall(html)}


@retry(stop=stop_after_attempt(5), wait=wait_exponential(min=2, max=60))
def download(url: str, out: Path) -> Path:
    if out.exists():                       # idempotent reruns
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            f.writelines(r.iter_content(1 << 20))
    tmp.rename(out)
    return out


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def update_manifest(rows: list[dict], manifest: Path) -> None:
    existing = {}
    if manifest.exists():
        with open(manifest) as f:
            existing = {r["quarter"]: r for r in csv.DictReader(f)}
    for r in rows:
        existing[r["quarter"]] = r
    with open(manifest, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["quarter", "url", "sha256", "bytes", "downloaded_at"])
        w.writeheader()
        for q in sorted(existing):
            w.writerow(existing[q])


def run(quarters: list[str] | None = None) -> None:
    cfg = settings()["faers"]
    quarters = [q.upper() for q in (quarters or cfg["quarters"])]
    links = quarter_links(cfg["index_url"])
    raw = data_dir() / "raw"
    rows = []
    for q in quarters:
        if q not in links:
            raise SystemExit(f"Quarter {q} not listed on FDA page")
        zpath = raw / f"faers_ascii_{q}.zip"
        log.info(f"downloading {q}")
        download(links[q], zpath)
        rows.append({"quarter": q, "url": links[q], "sha256": sha256(zpath),
                     "bytes": zpath.stat().st_size,
                     "downloaded_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")})
        dest = raw / q
        if not dest.exists():
            with zipfile.ZipFile(zpath) as z:
                z.extractall(dest)
        log.info(f"ready {q}")
    update_manifest(rows, raw / "manifest.csv")


if __name__ == "__main__":
    import sys
    run(sys.argv[1:] or None)
