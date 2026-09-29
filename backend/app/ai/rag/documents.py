"""HR policy documents: markdown with a small front-matter block, chunked by numbered section.

A section can narrow the countries it applies to with a marker on the line after its heading:
    ### 4.2 India — Casual Leave
    <!-- countries: IN -->
Sections without a marker inherit the document's countries (ALL = every country).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

HEADING = re.compile(r"^(#{2,3})\s+(?:(\d+(?:\.\d+)*)\.?\s+)?(.+?)\s*$")
COUNTRIES_MARKER = re.compile(r"<!--\s*countries:\s*([A-Za-z, ]+?)\s*-->")
ALL = "ALL"


def _list(value: str) -> list[str]:
    return [v.strip().upper() for v in value.split(",") if v.strip()]


@dataclass
class PolicyDoc:
    id: str
    title: str
    body: str  # markdown without front matter
    version: str = ""
    effective: str = ""
    countries: list[str] = field(default_factory=lambda: [ALL])
    leave_types: list[str] = field(default_factory=list)
    owner: str = "Human Resources"
    source: str = "builtin"  # builtin | uploaded

    @property
    def content_hash(self) -> str:
        raw = "|".join([self.title, self.version, ",".join(self.countries), ",".join(self.leave_types), self.body])
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        return {**asdict(self), "content_hash": self.content_hash}


@dataclass
class Chunk:
    id: str
    doc_id: str
    doc_title: str
    section: str  # "4.2"
    heading: str  # "India — Casual Leave"
    path: str  # "4. Rules by country and leave type › 4.2 India — Casual Leave"
    text: str
    countries: list[str]
    leave_types: list[str]

    def to_dict(self) -> dict:
        return asdict(self)

    def applies_to(self, country: str | None) -> bool:
        return ALL in self.countries or (country is not None and country.upper() in self.countries)


def parse_markdown(text: str, source: str = "builtin", fallback_id: str | None = None) -> PolicyDoc:
    meta: dict[str, str] = {}
    body = text.lstrip("﻿")
    if body.startswith("---"):
        end = body.find("\n---", 3)
        if end != -1:
            for line in body[3:end].strip().splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip()
            body = body[end + 4:].lstrip("\n")
    title = meta.get("title") or next((ln[2:].strip() for ln in body.splitlines() if ln.startswith("# ")), None) or fallback_id or "Policy"
    doc_id = meta.get("id") or fallback_id or re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    countries = _list(meta.get("countries", ALL)) or [ALL]
    return PolicyDoc(
        id=doc_id,
        title=title,
        body=body.strip() + "\n",
        version=meta.get("version", ""),
        effective=meta.get("effective", ""),
        countries=[ALL] if ALL in countries else countries,
        leave_types=_list(meta.get("leave_types", "")),
        owner=meta.get("owner", "Human Resources"),
        source=source,
    )


def load_builtin(directory: str | Path) -> list[PolicyDoc]:
    return [parse_markdown(p.read_text(encoding="utf-8"), "builtin", p.stem) for p in sorted(Path(directory).glob("*.md"))]


def sections(doc: PolicyDoc) -> list[dict]:
    """The document split at ## / ### headings, for chunking and for the source viewer."""
    result: list[dict] = []
    current: dict | None = None
    parent: dict | None = None
    for line in doc.body.splitlines():
        m = HEADING.match(line)
        if m:
            level = len(m.group(1))
            current = {"level": level, "number": m.group(2) or "", "heading": m.group(3).strip(), "lines": [], "countries": None}
            if level == 2:
                parent = current
                current["parent"] = None
            else:
                current["parent"] = parent
            result.append(current)
            continue
        if current is None:
            continue  # title and preamble
        marker = COUNTRIES_MARKER.search(line)
        if marker:
            current["countries"] = _list(marker.group(1))
            continue
        current["lines"].append(line)

    out = []
    for s in result:
        countries = s["countries"] or (s["parent"]["countries"] if s["parent"] and s["parent"]["countries"] else None) or doc.countries
        title = f"{s['number']} {s['heading']}".strip()
        path = f"{s['parent']['number']}. {s['parent']['heading']} › {title}" if s["parent"] else (f"{s['number']}. {s['heading']}" if s["number"] else s["heading"])
        out.append({
            "level": s["level"],
            "number": s["number"],
            "heading": s["heading"],
            "title": title,
            "path": path,
            "anchor": _anchor(s["number"] or s["heading"]),
            "markdown": "\n".join(s["lines"]).strip(),
            "countries": countries,
        })
    return out


def _anchor(value: str) -> str:
    return "s-" + re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def chunk(doc: PolicyDoc, max_words: int = 180, overlap: int = 30) -> list[Chunk]:
    chunks: list[Chunk] = []
    for s in sections(doc):
        text = s["markdown"]
        if not text:
            continue
        words = text.split()
        windows = [words] if len(words) <= max_words else [words[i:i + max_words] for i in range(0, len(words) - overlap, max_words - overlap)]
        for n, w in enumerate(windows):
            section = s["number"] or s["anchor"]
            chunks.append(Chunk(
                id=f"{doc.id}#{section}" + (f"-{n + 1}" if len(windows) > 1 else ""),
                doc_id=doc.id,
                doc_title=doc.title,
                section=s["number"],
                heading=s["heading"],
                path=s["path"],
                text=" ".join(w),
                countries=s["countries"],
                leave_types=doc.leave_types,
            ))
    return chunks
