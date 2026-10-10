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
- Open with the concrete problem or situation the work started from, in a few short paragraphs, not a thesis statement.
- Use short paragraphs; an occasional one-sentence paragraph for emphasis, in your own words.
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
    contractions, sentence_words = [], []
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
        contractions.append(len(re.findall(r"\b\w+['’](?:m|s|re|ve|ll|d|t)\b", body)) / max(1, count / 100))
        sentence_words.extend(len(x.split()) for p in paragraphs for x in re.split(r"(?<=[.!?])\s+", p) if len(x.split()) > 1)
    if not words:
        return {"articles": 0}
    return {"articles": len(words), "median_article_words": int(statistics.median(words)),
            "median_paragraph_words": int(statistics.median(paragraph_words)) if paragraph_words else 45,
            "headings_per_1000_words": round(statistics.mean(headings), 1),
            "bullets_per_1000_words": round(statistics.mean(bullets), 1),
            "first_person_per_100_words": round(statistics.mean(first_person), 1),
            "one_sentence_paragraph_share": round(sum(one_sentence) / max(1, len(one_sentence)), 2),
            "contractions_per_100_words": round(statistics.median(contractions), 2),
            "median_sentence_words": int(statistics.median(sentence_words)) if sentence_words else 15}


def style_targets(profile: dict) -> str:
    """Concrete, measured targets; raw numbers alone were ignored by the model."""
    if not profile.get("articles") or "median_paragraph_words" not in profile:
        return ""
    lines = [f"Measured from {profile['articles']} published articles — match these:",
             f"- Paragraphs average about {profile['median_paragraph_words']} words. About "
             f"{round(100 * profile['one_sentence_paragraph_share'])}% of paragraphs are a single sentence; never write a paragraph over 60 words.",
             f"- Sentences average about {profile['median_sentence_words']} words.",
             f"- First person throughout (about {profile['first_person_per_100_words']} uses of I/my/me per 100 words)."]
    if profile.get("contractions_per_100_words", 1) < 0.5:
        lines.append("- Do not use contractions: write \"I do not\", \"it is\", \"I have\", \"does not\".")
    return "\n".join(lines)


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


def style_examples(articles: list, evidence_text: str, words: int, similarity, topic_overlap: float = 0.35) -> list[dict]:
    """Two excerpts chosen for voice, not topic: the preferred references, swapping out any that share the
    evidence's topic for the least similar other article (a same-topic example gets echoed into the draft)."""
    if not articles:
        return []
    overlap = {a.slug: similarity(evidence_text, a.title + " " + a.summary) for a in articles}
    unrelated = [a for a in sorted(articles, key=lambda a: overlap[a.slug]) if overlap[a.slug] < topic_overlap]
    chosen = [a for a in articles if a.slug in PREFERRED and overlap[a.slug] < topic_overlap]
    for article in unrelated:
        if len(chosen) >= 2:
            break
        if article not in chosen:
            chosen.append(article)
    if not chosen:
        chosen = sorted(articles, key=lambda a: overlap[a.slug])[:1]
    per = max(120, words // len(chosen))
    return [{"title": a.title, "excerpt": excerpt(a, per)} for a in chosen[:2]]
