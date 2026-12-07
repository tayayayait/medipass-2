"""Render official competition submission PDFs via local Headless Chrome/Edge.

Generates two publication-grade A4 PDFs under ``docs/output/``:
  1. 타야야야잇_병원비패스_기획제안서.pdf
  2. 타야야야잇_병원비패스_증빙설명자료.pdf

Run:
  uv run python scripts/build_submission_pdfs.py
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "docs" / "pdf_src"
OUT_DIR = ROOT / "docs" / "output"

JOBS_V1: list[tuple[str, str]] = [
    ("proposal.html", "타야야야잇_병원비패스_기획제안서.pdf"),
    ("evidence.html", "타야야야잇_병원비패스_증빙설명자료.pdf"),
]
JOBS_V2: list[tuple[str, str]] = [
    ("proposal_v2.html", "타야야야잇_병원비패스_2_1_0_기획제안서.pdf"),
    ("evidence_v2.html", "타야야야잇_병원비패스_2_1_0_증빙설명자료.pdf"),
]
JOBS_FINAL: list[tuple[str, str]] = [
    ("proposal_v2.html", "타야야야잇_병원비패스_기획제안서.pdf"),
    ("evidence_v2.html", "타야야야잇_병원비패스_증빙설명자료.pdf"),
    ("proposal_v2.html", "타야야야잇_병원비패스_2_1_0_기획제안서.pdf"),
    ("evidence_v2.html", "타야야야잇_병원비패스_2_1_0_증빙설명자료.pdf"),
]


def _find_browser() -> Path:
    candidates = [
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    ]
    for path in candidates:
        if path.exists():
            return path
    for name in ("chrome", "google-chrome", "msedge", "chromium"):
        found = shutil.which(name)
        if found:
            return Path(found)
    raise RuntimeError("Headless Chrome or Microsoft Edge executable not found.")


def render_pdf(browser: Path, html_path: Path, pdf_path: Path) -> None:
    file_url = html_path.resolve().as_uri()
    cmd = [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path.resolve()}",
        file_url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not pdf_path.exists() or pdf_path.stat().st_size == 0:
        raise RuntimeError(
            f"PDF render failed for {html_path.name} (rc={proc.returncode}): {proc.stderr.strip()}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Render MediPass competition submission PDFs")
    parser.add_argument(
        "--version",
        choices=("v1", "v2", "final", "all"),
        default="final",
        help="v1: 1.0.1 유지, v2: 2.1.0 버전명 PDF, final: 공식 제출본 + 2.1.0 PDF 교체, all: 전체",
    )
    args = parser.parse_args()
    jobs: list[tuple[str, str]] = []
    if args.version in ("v1", "all"):
        jobs.extend(JOBS_V1)
    if args.version == "v2":
        jobs.extend(JOBS_V2)
    if args.version in ("final", "all"):
        jobs.extend(JOBS_FINAL)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    browser = _find_browser()
    print(f"Using headless browser: {browser}")
    for html_name, pdf_name in jobs:
        src = SRC_DIR / html_name
        dst = OUT_DIR / pdf_name
        if not src.exists():
            raise FileNotFoundError(f"Missing source HTML: {src}")
        render_pdf(browser, src, dst)
        size_kb = dst.stat().st_size / 1024
        print(f"  [OK] {dst.name} ({size_kb:.1f} KB) -> {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
