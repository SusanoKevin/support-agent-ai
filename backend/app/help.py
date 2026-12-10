"""The help center: each policy doc as an article, one section per rule (log D45).

Read from the same files ingest loads into the knowledge base, so a cited section and the article it
links to never drift apart. The section order matches the chunk ids (`doc:section:window`).
"""

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.rag.chunking import TIERS_LINE, _parse_tiers

POLICIES_DIR = Path(__file__).resolve().parents[1] / "data" / "policies"
NOT_SLUG = re.compile(r"[^a-z0-9]+")


def slugify(heading: str) -> str:
    """Same rule as `helpSlug` in frontend/lib/citations.ts."""
    return NOT_SLUG.sub("-", heading.lower()).strip("-")


@dataclass(frozen=True)
class Section:
    heading: str
    slug: str
    text: str
    tiers: tuple[str, ...]


@dataclass(frozen=True)
class Article:
    doc: str
    title: str
    sections: tuple[Section, ...]

    def as_dict(self) -> dict[str, object]:
        return {"doc": self.doc, "title": self.title,
                "sections": [{"heading": s.heading, "slug": s.slug, "text": s.text, "tiers": list(s.tiers)}
                             for s in self.sections]}


def _article(doc: str, markdown: str) -> Article:
    title_part, *sections = re.split(r"^## ", markdown, flags=re.MULTILINE)
    title = title_part.strip().removeprefix("# ").strip() or doc.title()
    parsed = []
    for section in sections:
        heading, _, body = section.partition("\n")
        parsed.append(Section(heading=heading.strip(), slug=slugify(heading), text=TIERS_LINE.sub("", body).strip(),
                              tiers=_parse_tiers(body)))
    return Article(doc=doc, title=title, sections=tuple(parsed))


@lru_cache
def load_help() -> tuple[Article, ...]:
    return tuple(_article(path.stem, path.read_text()) for path in sorted(POLICIES_DIR.glob("*.md")))


def find_article(doc: str) -> Article | None:
    return next((a for a in load_help() if a.doc == doc), None)
