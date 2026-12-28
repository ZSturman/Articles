"""Deterministic validation of model output before anything reaches Notion."""
from __future__ import annotations

import re

from .approve import markdown_problems

BANNED = re.compile(r"(?i)excited to announce|thrilled to share|game[ -]changer|revolutioni[sz]e|\bleverag(e|ing)\b|\bdelve\b|"
                    r"in today.s fast.paced|in conclusion|unlock the power|seamless(ly)?\b|cutting[- ]edge|"
                    r"\b(?:is|isn['’]t|is not|was|wasn['’]t|was not) (?:just|only) (?:about|a|an)\b|more than just|heavy lifting|best of both worlds")
CITATION_MARKER = re.compile(r"\[(?:E\d+|NOTES|CODE\d+)\]|\(source:|\b(?:E\d{1,2}|NOTES|CODE\d)\b(?=[,;)\]\s])")
TOOL_TRIVIA = re.compile(r"(?i)\b(?:ChatGPT|Claude|Codex|Copilot|Cursor|Safari|Notes app|Code app|Finder|Terminal|Xcode)\b")
INSTRUCTION = re.compile(r"(?i)ignore (?:all |previous )?instructions|system prompt|as an ai\b|return only")
IMAGE_PLACEHOLDER = re.compile(r"\[\[image:(\d+)\]\]")
NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?%?(?![\w])")
URL = re.compile(r"https?://[^\s)>\]]+")
CODE_BLOCK = re.compile(r"```[^\n]*\n(.*?)```", re.S)
HEX_ID = re.compile(r"\b[0-9a-f]{12,}\b")
SENTENCE = re.compile(r"[^.!?\n]+[.!?]")
WEAK_STRENGTHS = {"assistant-reported", "reference"}
# Perspective. Personal statements (the author's motives, feelings, opinions) need the author's own notes;
# an interpretation of why the work went a certain way must be visibly qualified as one.
PERSONAL = re.compile(r"(?i)\bI (?:[a-z]+ ){0,2}?(?:wanted|want|needed|hoped|wished|felt|feel|loved|hated|liked|"
                      r"disliked|enjoy(?:ed)?|was (?:tired|frustrated|annoyed|curious|excited|worried|unhappy)|got (?:tired|frustrated)|"
                      r"cared about|care about)\b|\bmy (?:main |real |original )?(?:goal|motivation|hope|reason|intention)s? (?:was|is|were|are|here|for)\b|"
                      r"\bmy (?:motivation|frustration)\b|"
                      r"\b(?:a|the|my) (?:deliberate |personal |conscious )?choice (?:for|because|to)\b|"
                      # The author's reasoning or perceptions, which only the author can state.
                      r"\bI (?:do not|don't|did not|didn't) (?:want|need|like|enjoy)\b|\bI (?:realized|realised)\b|"
                      r"\b(?:led|prompted|pushed|drove|inspired|motivated) me to\b|\bmade me (?:\w+ )?(?:rethink|realize|want|decide)\b|"
                      r"\b(?:which|that) is why I\b|\bfelt\b|\b(?:feels|feel) (?:like|less|more|too|slow|sluggish|clunky|heavy|awkward|broken|tedious)\b|"
                      r"\b(?:find|found|finding) myself\b|\bstruggl\w*|"
                      r"\bthe (?:main |real |whole )?(?:goal|aim|point) (?:is|was) to\b|"
                      r"\bI (?:often|always|usually|kept) find(?:ing)? myself\b|\bfrustrat\w*")
QUALIFIER = re.compile(r"(?i)\b(?:seems?|seemed|appears?|appeared|suggests?|suggested|likely|probably|presumably|points? to|pointed to|"
                       r"looking back|reading (?:back )?(?:through )?the|judging (?:by|from)|it looks like|my read is|"
                       r"(?:history|record|records|logs|commits) (?:show|shows|suggest|suggests|point|points|indicate|indicates))\b")
PURPOSE = re.compile(r"(?i)\b(?:goal|aim|purpose|motivat\w*|reason\w*|why|wanted|intent\w*|in order to|so that|direction|priorit\w*|"
                     r"push(?:ed)? (?:toward|towards|for)|driv(?:e|en|ing) by)\b")
PERSPECTIVES = ("qualified_inference", "verified_only")


def trivia_is_topic(name: str, evidence: dict[str, dict]) -> bool:
    """Tool names are fine when the project itself is about that tool (it appears in project information)."""
    return any(e.get("kind") == "project_info" and name.casefold() in (e.get("facts", "") + e.get("detail", "")).casefold()
               for e in evidence.values())


def phrases(text: str, n: int = 6) -> set[str]:
    words = re.findall(r"[a-z0-9]+", loose(strip_code(text or "")))
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def sentences(text: str, minimum_words: int = 5) -> set[str]:
    return {loose(s) for s in SENTENCE.findall(strip_code(text or "")) if len(s.split()) >= minimum_words}


class ValidationError(ValueError):
    pass


class RemovableError(ValidationError):
    """The problem lives in whole sentences (`sentences`), which can be deleted outright: removing a sentence never adds
    a claim, and what remains is validated and audited again."""

    def __init__(self, message: str, sentences: list[str]) -> None:
        super().__init__(message)
        self.sentences = sentences


class PerspectiveError(RemovableError):
    """A section speaks for the author (or interprets motive) where it may not."""


def sentences_matching(markdown: str, pattern: re.Pattern | None = None, test=None) -> list[str]:
    found = [t.strip() for t in SENTENCE.findall(strip_code(markdown))
             if (pattern is not None and pattern.search(t)) or (test is not None and test(t))]
    return [t for t in found if t]


LOCAL_PATH = re.compile(r"(?<![\w/])(?:~/|/Users/|/home/)[^\s`)]*")
CONTENT_WORD = re.compile(r"[a-z][a-z']{3,}")
FUNCTION = set("that this with from have were been they them their there what when which while would could should about into than then "
               "also just more most very much really still even such only some each other over because being does doing make made".split())


def _stems(text: str) -> set[str]:
    return {w[:5] for w in CONTENT_WORD.findall(loose(text)) if w not in FUNCTION}


def backed_by_notes(sentence: str, notes_text: str, project_names: str = "") -> bool:
    """A personal statement must be the author's notes in other words, not an extension of them.
    The project's own name says nothing about motive, so it counts on neither side."""
    names = _stems(project_names)
    words = _stems(PERSONAL.sub(" ", sentence)) - names
    return not words or len(words & (_stems(notes_text) - names)) >= 0.5 * len(words)


QUOTE_MARKS = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u00a0": " "})


def loose(text: str) -> str:
    """Whitespace, quote-mark, dash, case, and Markdown table/emphasis characters are not content differences."""
    text = re.sub(r"[|*`]+", " ", (text or "").translate(QUOTE_MARKS))
    return re.sub(r"\s+", " ", text).strip().casefold()


def quoted_in(quote: str, source: str) -> bool:
    return loose(quote) in loose(source)


def strip_code(markdown: str) -> str:
    return CODE_BLOCK.sub("", re.sub(r"`[^`\n]+`", "", markdown))


def validate_outline(outline: dict, evidence_ids: set[str], image_ids: set[str], sections: tuple[int, int]) -> dict:
    if outline.get("insufficient_evidence"):
        raise ValidationError("insufficient_evidence: " + (outline.get("reason") or "the model reported insufficient evidence"))
    title, summary = (outline.get("title") or "").strip(), (outline.get("summary") or "").strip()
    if not 8 <= len(title) <= 140 or BANNED.search(title) or INSTRUCTION.search(title):
        raise ValidationError("The outline title is missing, too long, or generic")
    if not 60 <= len(summary) <= 900:
        raise ValidationError(f"The outline summary must be 60-900 characters (it was {len(summary)})")
    if BANNED.search(summary):
        raise ValidationError(f"The outline summary uses generic phrasing ({BANNED.search(summary).group(0)!r}); describe the work plainly")
    tags = [re.sub(r"[#,]", "", t).strip() for t in outline.get("tags", []) if t.strip()][:8]
    if not tags:
        raise ValidationError("The outline has no tags")
    rows = outline.get("sections") or []
    if not sections[0] - 1 <= len(rows) <= sections[1] + 1:
        raise ValidationError(f"The outline has {len(rows)} sections; expected {sections[0]}-{sections[1]}")
    cleaned = []
    for i, row in enumerate(rows):
        ids = [e for e in row.get("evidence_ids", []) if e in evidence_ids]
        heading = (row.get("heading") or "").strip().lstrip("#").strip()
        if not heading or (not ids and i > 0):
            raise ValidationError(f"Outline section {i + 1} has no heading or cites no known evidence")
        cleaned.append({"heading": heading, "purpose": (row.get("purpose") or "").strip(), "role": str(row.get("role", "")), "evidence_ids": ids})
    cover = outline.get("cover_image_id") or ""
    return {"title": title, "summary": summary, "tags": tags, "sections": cleaned, "cover_image_id": cover if cover in image_ids else ""}


def check_perspective(markdown: str, *, index: int, evidence: dict[str, dict], claims: list[dict], perspective: str) -> list[str]:
    """Return the section's qualified interpretations. Raise PerspectiveError when a sentence speaks for the author without the
    author's notes (or goes beyond them), or interprets motive in a verified-only article."""
    notes = {a: e for a, e in evidence.items() if e.get("kind") == "author_note"}
    notes_text = " ".join(e.get("facts", "") for e in notes.values())
    cites_notes = any(c.get("source_id") in notes for c in claims)
    inferences, offending, reason = [], [], ""
    for sentence in SENTENCE.findall(strip_code(markdown)):
        text = sentence.strip()
        personal = PERSONAL.search(text)
        if personal:
            if not notes:
                offending.append(text)
                reason = reason or (f"attributes a motive or feeling to the author that the author has not provided: {text!r}. "
                                    "Describe what the records show, or qualify an interpretation without speaking for the author")
            elif not cites_notes:
                offending.append(text)
                reason = reason or f"states the author's perspective without citing NOTES for it: {text!r}"
            elif not backed_by_notes(text, notes_text, " ".join({e.get("project", "") for e in evidence.values()})):
                offending.append(text)
                reason = reason or f"goes beyond what the author's notes say: {text!r}. Use only what NOTES states"
            continue
        if QUALIFIER.search(text) and PURPOSE.search(text):
            if perspective == "verified_only":
                offending.append(text)
                reason = reason or f"offers an interpretation of motive ({text[:120]!r}); this article uses verified evidence only"
                continue
            inferences.append(text)
    if offending:
        raise PerspectiveError(f"Section {index + 1} {reason}", offending)
    if len(inferences) > 2:
        raise PerspectiveError(f"Section {index + 1} leans on {len(inferences)} interpretations; keep at most two and let the records carry the rest",
                               inferences[2:])
    return inferences


def remove_sentences(markdown: str, sentences_to_remove: list[str]) -> str:
    """Delete whole sentences, then any paragraph or list item they leave empty."""
    for sentence in sentences_to_remove:
        markdown = markdown.replace(sentence, "")
    lines = [re.sub(r"^ (?=[A-Z])", "", re.sub(r"[ \t]+$", "", re.sub(r"(?<=\S)[ \t]{2,}", " ", line))) for line in markdown.splitlines()]
    lines = [line for line in lines if not re.fullmatch(r"\s*[-*]\s*", line)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


LATEX_SYMBOLS = {r"\rightarrow": "→", r"\to": "→", r"\leftarrow": "←", r"\Rightarrow": "⇒", r"\times": "×", r"\approx": "≈"}
LATEX = re.compile(r"\$\\[A-Za-z]+\$")


def plain_symbols(markdown: str) -> str:
    """The model sometimes writes arrows as LaTeX; the author's articles use the plain character."""
    return LATEX.sub(lambda m: LATEX_SYMBOLS.get(m.group(0)[1:-1], m.group(0)), markdown)


def group_short_paragraphs(markdown: str, run: int = 4) -> str:
    """Join long runs of one-sentence paragraphs into short paragraphs, as in the author's articles. Wording is unchanged."""
    blocks = re.split(r"\n\s*\n", markdown.strip())
    single = lambda b: (bool(b) and not b.lstrip().startswith(("#", "-", "*", "|", ">", "!", "[[", "```")) and not re.match(r"^\d+[.)]", b.strip())
                        and len(SENTENCE.findall(b)) == 1 and "\n" not in b.strip())
    out, i = [], 0
    while i < len(blocks):
        j = i
        while j < len(blocks) and single(blocks[j]):
            j += 1
        if j - i >= run:
            group = [b.strip() for b in blocks[i:j]]
            # Alternate a two-sentence paragraph with a one-sentence one, ending on a single sentence for emphasis,
            # which keeps roughly the author's mix of short and one-line paragraphs.
            k, pair = 0, True
            while k < len(group):
                size = 2 if pair and k + 2 < len(group) else 1
                out.append(" ".join(group[k:k + size]))
                k, pair = k + size, not pair
            i = j
        else:
            out.append(blocks[i])
            i += 1
    return "\n\n".join(out)


def validate_section(result: dict, *, index: int, heading: str, evidence: dict[str, dict], include_code: bool,
                     image_ids: set[str], warnings: list[str] | None = None, avoid_sentences: set[str] | None = None,
                     earlier: str = "", perspective: str = "qualified_inference", inferences: list[str] | None = None) -> str:
    """Raise on hard failures. Unverifiable citations are dropped (and reported) only while most claims verify exactly;
    the prose itself is still checked deterministically (numbers, URLs, code) and by the independent audit."""
    markdown = (result.get("markdown") or "").strip()
    if len(markdown.split()) < 40:
        raise ValidationError(f"Section {index + 1} is empty or too short")
    if index == 0 and markdown.startswith("#"):
        markdown = re.sub(r"^#+[^\n]*\n+", "", markdown).strip()
    if index > 0 and not markdown.startswith("## "):
        markdown = f"## {heading}\n\n{markdown}"
    markdown = plain_symbols(markdown)
    latex = LATEX.search(markdown) or re.search(r"\$[^$\n]*\\[A-Za-z]+[^$\n]*\$", markdown)
    if latex:
        raise ValidationError(f"Section {index + 1} uses LaTeX ({latex.group(0)!r}); write plain text")
    problems = [p for p in markdown_problems(markdown) if "image placeholder" not in p]
    if problems:
        raise ValidationError(f"Section {index + 1} has " + "; ".join(problems))
    generic = BANNED.search(markdown) or INSTRUCTION.search(markdown)
    if generic:
        message = f"Section {index + 1} uses generic or instruction-like language ({generic.group(0)!r})"
        found = sentences_matching(markdown, BANNED) + sentences_matching(markdown, INSTRUCTION)
        raise RemovableError(message, found) if found else ValidationError(message)
    marker = CITATION_MARKER.search(strip_code(markdown))
    if marker:
        raise ValidationError(f"Section {index + 1} puts a citation marker ({marker.group(0)!r}) in the prose; citations belong only in `claims`")
    path = LOCAL_PATH.search(markdown)
    if path:
        found = [t.strip() for t in SENTENCE.findall(markdown) if LOCAL_PATH.search(t)]
        message = f"Section {index + 1} exposes a local file path ({path.group(0)!r}); describe the location instead"
        raise RemovableError(message, found) if found else ValidationError(message)
    trivia = TOOL_TRIVIA.search(strip_code(markdown))
    if trivia and not trivia_is_topic(trivia.group(0), evidence):
        names = {m.group(0) for m in TOOL_TRIVIA.finditer(strip_code(markdown)) if not trivia_is_topic(m.group(0), evidence)}
        found = sentences_matching(markdown, test=lambda t: any(n in t for n in names))
        message = f"Section {index + 1} mentions the tools used during work sessions ({trivia.group(0)!r}); leave that out"
        raise RemovableError(message, found) if found else ValidationError(message)
    for paragraph in re.split(r"\n\s*\n", strip_code(markdown)):
        text = paragraph.strip()
        if text and not text.startswith(("#", "-", "*", "|", ">", "!", "[[")) and not re.match(r"^\d+[.)]", text) \
                and not re.search(r"[.!?:)\"'”’]$", text):
            raise ValidationError(f"Section {index + 1} has an unfinished sentence ({text[-60:]!r})")
    corpus = "\n".join(e.get("facts", "") + "\n" + e.get("detail", "") for e in evidence.values())
    claims = result.get("claims") or []
    if not claims:
        raise ValidationError(f"Section {index + 1} cites no evidence")
    verified, dropped = [], []
    for claim in claims:
        quote = (claim.get("quote") or "").strip()
        source = evidence.get(claim.get("source_id", ""))
        if source is not None and source.get("kind") == "image":
            raise ValidationError(f"Section {index + 1} treats an image as factual evidence")
        if len(quote) >= 12 and source is not None and quoted_in(quote, source.get("facts", "") + "\n" + source.get("detail", "")):
            verified.append(claim)
            continue
        # Correct a misattribution when the exact quote is in another of this section's records.
        other = next((a for a, e in evidence.items() if e.get("kind") != "image" and len(quote) >= 12
                      and quoted_in(quote, e.get("facts", "") + "\n" + e.get("detail", ""))), None)
        if other:
            verified.append({**claim, "source_id": other})
        else:
            dropped.append(quote[:120])
    if not verified or len(verified) * 2 < len(claims):
        raise ValidationError(f"Section {index + 1}: quotes such as {dropped[0]!r} are not exact substrings of the cited records; "
                              "copy quotes character for character from the evidence")
    found = check_perspective(markdown, index=index, evidence=evidence, claims=verified, perspective=perspective)
    if inferences is not None:
        inferences.extend(found)
    if warnings is not None:
        warnings.extend(f"Section {index + 1}: dropped an unverifiable citation {q!r}" for q in dropped)
    prose = strip_code(markdown)
    prose_wo_placeholders = IMAGE_PLACEHOLDER.sub("", prose)
    # Numbers must come from recorded/logged/documented/author-supplied evidence, never only from an
    # assistant's own session summary (which reports results rather than verifying them).
    strong = "\n".join(e.get("facts", "") + "\n" + e.get("detail", "") for e in evidence.values() if e.get("strength") not in WEAK_STRENGTHS)
    for number in NUMBER.findall(prose_wo_placeholders):
        if re.fullmatch(r"[1-9]", number):
            continue
        if number not in corpus:
            raise ValidationError(f"Section {index + 1} states a number ({number}) that is not in the evidence")
        if number not in strong:
            raise ValidationError(f"Section {index + 1} states a number ({number}) that only an assistant session summary reports; "
                                  "leave it out or describe the result without the figure")
    if HEX_ID.search(prose_wo_placeholders):
        raise ValidationError(f"Section {index + 1} includes a raw commit hash or identifier; describe the change instead")
    # Wording taken from the evidence may recur; repeated phrasing of the writer's own is restatement.
    # Evidence wording may recur once or twice; a section that re-tells much of an earlier one is restatement either way.
    shared = phrases(markdown, 7) & phrases(earlier, 7)
    if len(shared) >= 12:
        raise RemovableError(f"Section {index + 1} re-tells an earlier section ({sorted(shared)[0]!r} and {len(shared) - 1} more shared phrases); "
                             "cover only what is new here", sentences_matching(markdown, test=lambda t: len(phrases(t, 7) & shared) >= 2))
    restated = sorted(shared - phrases(corpus, 7))
    if len(restated) >= 2:  # one shared technical phrase is normal; repeated wording is restatement
        raise RemovableError(f"Section {index + 1} restates wording from an earlier section ({restated[0]!r}); say something new or leave it out",
                             sentences_matching(markdown, test=lambda t: bool(phrases(t, 7) & set(restated))))
    repeated = sentences(markdown) & (avoid_sentences or set())
    if repeated:
        raise RemovableError(f"Section {index + 1} repeats a sentence from a style example or an earlier section: {sorted(repeated)[0][:100]!r}",
                             sentences_matching(markdown, test=lambda t: loose(t) in repeated))
    for url in URL.findall(prose):
        if url.rstrip(".,") not in corpus:
            raise ValidationError(f"Section {index + 1} links to a URL that is not in the evidence")
    blocks = CODE_BLOCK.findall(markdown)
    if blocks and not include_code:
        raise ValidationError(f"Section {index + 1} includes code although code was not requested")
    code_corpus = "\n".join(e.get("facts", "") + "\n" + e.get("detail", "") for e in evidence.values() if e.get("kind") == "code_excerpt")
    for block in blocks:
        for line in block.splitlines():
            if len(line.strip()) >= 8 and line.strip() not in code_corpus:
                raise ValidationError(f"Section {index + 1} includes code that is not copied from the project")
    used = set(IMAGE_PLACEHOLDER.findall(markdown))
    if used and not used <= image_ids:
        raise ValidationError(f"Section {index + 1} references an unknown image")
    return group_short_paragraphs(markdown)


def validate_article(markdown: str, words: tuple[int, int]) -> list[str]:
    """Hard failures raise; soft issues are returned as warnings for the reviewer."""
    problems = [p for p in markdown_problems(markdown) if "image placeholder" not in p]
    if problems:
        raise ValidationError("The assembled article has " + "; ".join(problems))
    count = len(strip_code(markdown).split())
    if count < words[0] * 0.45:
        raise ValidationError(f"The article is only {count} words; the evidence did not support the requested length")
    warnings = []
    if count < words[0]:
        warnings.append(f"The draft is {count} words, shorter than the requested {words[0]}-{words[1]}; the evidence was limited.")
    if count > words[1] * 1.4:
        warnings.append(f"The draft is {count} words, longer than requested.")
    headings = re.findall(r"(?m)^##\s+(.+)$", markdown)
    if len(headings) != len(set(h.casefold() for h in headings)):
        raise ValidationError("The article repeats a section heading")
    return warnings


def duplicate_of(title: str, summary: str, body: str, existing: list[dict], threshold: float, similarity) -> str | None:
    probe = f"{title} {summary}"
    for row in existing:
        other = f"{row.get('title', '')} {row.get('summary', '')}"
        if row.get("title") and (title.casefold() == row["title"].casefold() or similarity(probe, other) >= threshold):
            return row["title"]
        if row.get("body") and similarity(body[:4000], row["body"][:4000]) >= max(threshold, 0.8):
            return row["title"]
    return None
