"""Web collection helpers for research: which site pages to read, search, batch fetch."""

from __future__ import annotations

from urllib.parse import urljoin, urlparse

from tinyfish import AsyncTinyFish

KEY_PAGES = ("how", "feature", "product", "shop", "collection", "menu", "plan", "pricing",
             "about", "story", "mission", "use", "why", "customer", "work", "service",
             "donate", "impact", "solution", "catalog", "range")
SKIP = ("login", "signin", "signup", "register", "legal", "privacy", "terms", "cookie",
        "careers", "jobs", "press-kit", "blog/", "account", "cart", "checkout")


def pick_internal_links(base: str, links: list[str], limit: int = 5) -> list[str]:
    """Same-site pages most likely to explain what the company is and sells."""
    host = urlparse(base).netloc.replace("www.", "")
    seen, ranked = set(), []
    for href in links:
        u = urljoin(base, href).split("#")[0].split("?")[0].rstrip("/")
        pu = urlparse(u)
        if pu.netloc.replace("www.", "") != host or u in seen or u == base.rstrip("/"):
            continue
        seen.add(u)
        path = pu.path.lower()
        score = sum(k in path for k in KEY_PAGES) - path.count("/") * 0.15
        if score > 0 and not any(x in path for x in SKIP):
            ranked.append((score, u))
    return [u for _, u in sorted(ranked, reverse=True)[:limit]]


async def search(tf: AsyncTinyFish, q: str, n: int = 6) -> list[dict]:
    try:
        r = await tf.search.query(q, location="US")
        return [{"title": x.title, "snippet": x.snippet, "url": x.url} for x in r.results[:n]]
    except Exception as e:
        return [{"error": str(e)}]


async def fetch_many(tf: AsyncTinyFish, urls: list[str], chars: int,
                      links: bool = False) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Fetch pages in one call; returns (url -> text, url -> links)."""
    urls = [u for u in dict.fromkeys(urls) if u.startswith("http")][:10]
    if not urls:
        return {}, {}
    try:
        r = await tf.fetch.get_contents(urls, format="markdown", links=links,
                                        image_links=False, per_url_timeout_ms=20000)
    except Exception:
        return {}, {}
    texts, found = {}, {}
    for p in r.results:
        if isinstance(p.text, str) and p.text.strip():
            texts[p.url] = p.text[:chars]
        if links:
            found[p.url] = list(p.links or [])
    return texts, found
