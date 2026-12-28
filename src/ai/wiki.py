"""Blue Archive Wiki API client and deterministic search-result selection."""

import difflib
import html
import os
import re
import unicodedata

import aiohttp

WIKI_API = os.getenv("BA_WIKI_API", "https://bluearchive.wiki/w/api.php")
WIKI_MAX_CHARS = 6000
WIKI_TOOL = {
    "type": "function",
    "function": {
        "name": "blue_archive_wiki",
        "description": (
            "Read the Blue Archive Wiki page about a student, character, school, club, event or game term. "
            "Use this first for anything about Blue Archive."
        ),
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "An English name or short title, e.g. 'Arona'."}},
            "required": ["query"],
        },
    },
}
STOPWORDS = set(
    "who what when where which why how is are was were the a an of in on at to for and or do does "
    "can you me tell about explain please kotori blue archive her his their she he it".split()
)


def html_to_text(page: str) -> str:
    page = re.sub(r"(?s)<(script|style)[^>]*>.*?</\\1>", " ", page)
    page = re.sub(r"(?i)</(p|tr|li|h[1-6]|div)>|<br[^>]*>", "\\n", page)
    page = html.unescape(re.sub(r"<[^>]+>", " ", page))
    lines = (" ".join(line.split()) for line in page.split("\\n"))
    return "\\n".join(line for line in lines if line)


def _normal_words(value: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.findall(r"\\w+", normalized)


def _base_title(title: str) -> str:
    """Ignore a trailing wiki disambiguator such as '(Swimsuit)' for name matching."""
    return re.sub(r"\\s*\\([^)]*\\)\\s*$", "", title).strip()


def select_wiki_title(query: str, titles: list[str], must_match: bool = False) -> str | None:
    """Choose the most query-relevant title instead of trusting MediaWiki's first hit."""
    query_words = [word for word in _normal_words(query) if word not in STOPWORDS]
    if not query_words:
        return None

    query_text = " ".join(query_words)
    query_set = set(query_words)
    ranked: list[tuple[float, int, str]] = []

    for position, title in enumerate(titles):
        base = _base_title(title)
        title_words = [word for word in _normal_words(base) if word not in STOPWORDS]
        title_set = set(title_words)
        if not title_set:
            continue

        overlap = len(query_set & title_set)
        phrase_match = " ".join(title_words) in query_text
        all_title_terms_match = title_set.issubset(query_set)

        if must_match and not (phrase_match or all_title_terms_match):
            continue
        if overlap == 0:
            continue

        coverage = overlap / len(title_set)
        query_coverage = overlap / len(query_set)
        similarity = difflib.SequenceMatcher(None, query_text, " ".join(title_words)).ratio()
        score = (
            (100 if query_text == " ".join(title_words) else 0)
            + (45 if phrase_match else 0)
            + (30 * coverage)
            + (12 * query_coverage)
            + (8 * similarity)
            - (position * 0.01)
        )
        ranked.append((score, -position, title))

    return max(ranked)[2] if ranked else None


class WikiService:
    """Small, stateless MediaWiki client used by the AI cog."""

    async def wiki_request(self, params: dict) -> dict:
        headers = {"User-Agent": "KotoriDiscordBot/1.0 (Tweetcord fork)"}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), headers=headers) as session:
            async with session.get(WIKI_API, params={**params, "format": "json"}) as resp:
                resp.raise_for_status()
                return await resp.json()

    async def lookup(self, query: str, must_match: bool = False) -> str:
        """Return the best matching wiki page for the query, or an empty string."""
        words = [word for word in _normal_words(query) if word not in STOPWORDS]
        if not words:
            return ""

        attempts = [" ".join(words)] + sorted(set(words), key=len, reverse=True)[:3]
        try:
            candidates: list[str] = []
            seen: set[str] = set()
            for attempt in attempts:
                data = await self.wiki_request({
                    "action": "query",
                    "list": "search",
                    "srsearch": attempt,
                    "srlimit": 5,
                })
                for hit in data.get("query", {}).get("search", []):
                    title = hit.get("title", "").strip()
                    if title and title.casefold() not in seen:
                        seen.add(title.casefold())
                        candidates.append(title)

            selected = select_wiki_title(query, candidates, must_match=must_match)
            if selected is None:
                return ""

            # If the best result cannot be parsed, try the next relevant candidate.
            remaining = [selected]
            remaining.extend(
                title for title in candidates
                if title != selected and select_wiki_title(query, [title], must_match=must_match) is not None
            )
            for title in remaining:
                try:
                    page = await self.wiki_request({
                        "action": "parse",
                        "page": title,
                        "prop": "text",
                        "redirects": 1,
                    })
                    page_text = html_to_text(page["parse"]["text"]["*"])[:WIKI_MAX_CHARS]
                    return f"Blue Archive Wiki page '{title}':\\n{page_text}"
                except (KeyError, aiohttp.ClientError, ValueError) as error:
                    print(f"Wiki page parse error for {title!r}: {error}", flush=True)
                    continue
        except Exception as error:
            print(f"Wiki error: {error}", flush=True)
        return ""
