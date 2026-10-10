"""Article voice from the author's own published articles (the repository corpus).

Short-form social voice comes from Social Drafts' `voice_profile`; long-form
voice is measured here from complete published articles so the two prompts
stay separate.
"""
from __future__ import annotations

import re
import statistics
from pathlib import Path

from publish.discover import discover_articles
from publish.state import PublishState

# Articles named by the author as primary style references.
PREFERRED = ("how-i-use-notion-to-track-my-projects", "the-wolf-project-reworking-a-real-world-project")

STYLE_GUIDE = """Write like the author's published articles:
- First person, plain and conversational, technically specific. Explain what was built, why, and how it behaves.
- Open with the real problem or situation that started the work, in a few short paragraphs, not a thesis statement.
- Use short paragraphs; an occasional one-sentence paragraph for emphasis ("That last part matters a lot.").
- `##` section headings phrased plainly (e.g. "Why I built it this way", "What I've been working on", "What comes next").
- Use bullet lists for concrete sets of things (requirements, components, remaining work).
- Name design decisions and tradeoffs, practical outcomes, current limitations, and remaining work honestly.
- Bold only for named UI elements, properties, or components.
- No hype, marketing language, rhetorical questions, emojis, or generic conclusions ("In conclusion", "game-changer", "revolutionize", "delve", "leverage")."""


def published_articles(repo_root: Path) -> list:
    state = PublishState(repo_root)
    return [a for a in discover_articles(repo_root)
            if str(a.raw_frontmatter.get("publishedAt", "")).strip() or state.is_published_anywhere(a.slug)]


def _paragraphs(body: str) -> list[str]:
    text = re.sub(r"```.*?```", "", body, flags=re.S)
    return [p.strip() for p in re.split(r"\n\s*\n", text)
            if p.strip() and not p.strip().startswith(("#", "!", "-", "*", "|", "[", ">")) and len(p.split()) > 3]


def style_profile(articles: list) -> dict:
    words, paragraph_words, headings, bullets, first_person, one_sentence = [], [], [], [], [], []
    for article in articles:
        body = article.body
        count = len(body.split())
        paragraphs = _paragraphs(body)
        words.append(count)
        paragraph_words.extend(len(p.split()) for p in paragraphs)
        headings.append(len(re.findall(r"(?m)^##\s", body)) / max(1, count / 1000))
        bullets.append(len(re.findall(r"(?m)^\s*[-*]\s", body)) / max(1, count / 1000))
        first_person.append(len(re.findall(r"\b(I|I'm|I've|my|me)\b", body)) / max(1, count / 100))
        one_sentence.extend(1 if len(re.findall(r"[.!?](\s|$)", p)) <= 1 else 0 for p in paragraphs)
    if not words:
        return {"articles": 0}
    return {"articles": len(words), "median_article_words": int(statistics.median(words)),
            "median_paragraph_words": int(statistics.median(paragraph_words)) if paragraph_words else 45,
            "headings_per_1000_words": round(statistics.mean(headings), 1),
            "bullets_per_1000_words": round(statistics.mean(bullets), 1),
            "first_person_per_100_words": round(statistics.mean(first_person), 1),
            "one_sentence_paragraph_share": round(sum(one_sentence) / max(1, len(one_sentence)), 2)}


def excerpt(article, words: int) -> str:
    """Opening of the article plus the start of one later section, trimmed to whole paragraphs."""
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", article.body)
    sections = re.split(r"(?m)^(?=##\s)", body)
    parts = [sections[0]] + ([sections[min(2, len(sections) - 1)]] if len(sections) > 1 else [])
    out, budget = [], words
    for part in parts:
        for paragraph in re.split(r"\n\s*\n", part.strip()):
            n = len(paragraph.split())
            if n == 0 or n > budget:
                continue
            out.append(paragraph.strip())
            budget -= n
        out.append("…")
    return "\n\n".join(out).strip()


def style_examples(articles: list, evidence_text: str, words: int, similarity) -> list[dict]:
    """Up to two excerpts: the most topically relevant article and a preferred reference."""
    if not articles:
        return []
    ranked = sorted(articles, key=lambda a: similarity(evidence_text, a.title + " " + a.summary), reverse=True)
    chosen = [ranked[0]]
    preferred = [a for a in articles if a.slug in PREFERRED and a.slug != ranked[0].slug]
    if preferred:
        chosen.append(preferred[0])
    per = max(120, words // len(chosen))
    return [{"title": a.title, "excerpt": excerpt(a, per)} for a in chosen]
