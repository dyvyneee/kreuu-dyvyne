"""KREUU's eyes on the internet: read links, get live news, search the web.

Standard library only. Everything here is defensive because links come from strangers:
- only http(s); private, loopback and cloud-metadata addresses are refused (no SSRF), on
  every redirect too;
- downloads are capped (3 MB) and time out;
- page text is treated as untrusted data by the engine (it never becomes instructions).

Search providers, best first (set in .env):
- KREUU_WEB_SEARCH=gemini  -> Google Search grounding through Gemini (needs billing on)
- TAVILY_API_KEY=...       -> Tavily web search API (free tier available)
- otherwise                -> Google News RSS + Wikipedia (free, no key)
"""
from __future__ import annotations

import html
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36 KREUU/0.4 (+https://kreuu.org)")
BROWSER_HEADERS = {"accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf,*/*;q=0.8",
                   "accept-language": "en-GB,en;q=0.9"}
FULL_TEXT_MIN = 1500   # fewer readable characters than this = probably a preview, try the full-page reader
MAX_BYTES = 3 * 1024 * 1024
URL_RE = re.compile(r"https?://[^\s<>()\"']+[^\s<>()\"'.,;:!?)]", re.I)


class WebError(RuntimeError):
    pass


@dataclass
class Source:
    title: str
    url: str
    snippet: str = ""
    source: str = ""
    date: str = ""


@dataclass
class Page:
    url: str
    title: str
    text: str
    kind: str = "web"           # web | pdf | docx | text | image
    data: bytes | None = None   # raw bytes for documents/images
    mime: str = ""
    extra: dict = field(default_factory=dict)


def find_urls(text: str) -> list[str]:
    seen, out = set(), []
    for u in URL_RE.findall(text or ""):
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


# ------------------------------------------------------------------ safe fetching
def _safe_ip(host: str, port: int) -> str:
    """Resolve a host and refuse it if ANY address is private, local or otherwise internal."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise WebError(f"I couldn't find the website {host}.") from exc
    ips = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast \
                or ip.is_unspecified or not ip.is_global:
            raise WebError("That link points to a private network address, so I won't open it.")
        ips.append(str(ip))
    if not ips:
        raise WebError(f"I couldn't find the website {host}.")
    return ips[0]


def _check_host(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise WebError("Only http and https links can be opened.")
    _safe_ip(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))


class _PinnedHTTP(http.client.HTTPConnection):
    """Connects to the address that was checked, not to a second DNS answer (no DNS-rebinding window)."""
    def connect(self):
        if getattr(self, "_tunnel_host", None):      # going through a configured proxy: it resolves the host
            return super().connect()
        self.sock = socket.create_connection((_safe_ip(self.host, self.port), self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def connect(self):
        if getattr(self, "_tunnel_host", None):
            return super().connect()
        sock = socket.create_connection((_safe_ip(self.host, self.port), self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)   # certificate still checked


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PinnedHTTP, req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PinnedHTTPS, req, context=ssl.create_default_context())


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_PinnedHTTPHandler(), _PinnedHTTPSHandler(), _SafeRedirect())


def fetch(url: str, timeout: float = 15, max_bytes: int = MAX_BYTES, headers: dict | None = None,
          check: bool = True) -> tuple[str, str, bytes]:
    """Returns (final_url, content_type, body)."""
    if check:
        _check_host(url)
    req = urllib.request.Request(url, headers={"user-agent": UA, **BROWSER_HEADERS, **(headers or {})})
    try:
        with _opener.open(req, timeout=timeout) as resp:
            body = resp.read(max_bytes + 1)
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            final = resp.geturl()
    except urllib.error.HTTPError as exc:
        raise WebError(f"The website answered with an error ({exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise WebError("I couldn't reach that website. It may be down or blocking bots.") from exc
    if len(body) > max_bytes:
        body = body[:max_bytes]
    return final, ctype, body


# ------------------------------------------------------------------ HTML -> text
class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form", "button", "iframe"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.in_title = False
        self.title = ""
        self.meta_desc = ""
        self.parts: list[str] = []
        self.main_parts: list[str] = []
        self.in_main = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag in ("article", "main"):
            self.in_main += 1
        elif tag == "meta":
            a = dict(attrs)
            if (a.get("name") or a.get("property") or "").lower() in ("description", "og:description"):
                self.meta_desc = self.meta_desc or (a.get("content") or "")
        if tag in self.BLOCK:
            self._add("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self.in_title = False
        elif tag in ("article", "main") and self.in_main:
            self.in_main -= 1
        if tag in self.BLOCK:
            self._add("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self._add(data)

    def _add(self, text):
        self.parts.append(text)
        if self.in_main:
            self.main_parts.append(text)


def _jsonld_body(raw: str) -> str:
    """Many news sites put the full article in JSON-LD (articleBody) even when the HTML is thin."""
    best = ""
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', raw, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except (json.JSONDecodeError, ValueError):
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                body = item.get("articleBody") or item.get("text")
                if isinstance(body, str) and len(body) > len(best):
                    best = body
                stack.extend(v for v in item.values() if isinstance(v, (dict, list)))
    return _tidy(best)


def _paragraphs(raw: str) -> str:
    """All real paragraphs on the page, in order (catches articles not wrapped in <article>)."""
    paras = []
    for p in re.findall(r"<p[^>]*>(.*?)</p>", re.sub(r"<(script|style|nav|footer|header|aside)[^>]*>.*?</\1>", " ", raw,
                                                         flags=re.S | re.I), re.S | re.I):
        t = _tidy(re.sub(r"<[^>]+>", " ", p))
        if len(t) >= 40:
            paras.append(t)
    return "\n\n".join(paras)


def html_to_text(raw: str) -> tuple[str, str, str]:
    """Returns (title, description, readable_text): the longest good version of the page's text."""
    p = _TextExtractor()
    try:
        p.feed(raw)
    except Exception:
        pass
    main = _tidy("".join(p.main_parts))
    whole = _tidy("".join(p.parts))
    candidates = [c for c in (_jsonld_body(raw), main, _paragraphs(raw)) if c]
    text = max(candidates, key=len) if candidates else whole
    if len(text) < 400:
        text = whole
    return _tidy(p.title), _tidy(p.meta_desc), text


def _tidy(t: str) -> str:
    t = html.unescape(t or "")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n\n", t)
    return t.strip()


def read_url(url: str, reader: str = "") -> Page:
    """Open a link and return its FULL readable text (web pages, PDFs, Word files, plain text, images).

    If the page blocks bots, builds itself with JavaScript, or only gives a short preview, and a
    reader service is configured (default r.jina.ai, free), we ask the reader for the full text."""
    try:
        page = _read_direct(url)
    except WebError as exc:
        if reader and url.lower().startswith(("http://", "https://")):
            _check_host(url)  # never let the reader be used to reach private addresses
            via = _read_via_reader(url, reader)
            if via:
                return via
        raise exc
    if reader and page.kind == "web" and len(page.text) < FULL_TEXT_MIN:
        via = _read_via_reader(url, reader)
        if via and len(via.text) > len(page.text):
            via.title = page.title or via.title
            return via
    return page


def _read_via_reader(url: str, reader: str) -> Page | None:
    try:
        _, _, body = fetch(reader.rstrip("/") + "/" + url, check=False, timeout=30,
                           headers={"accept": "text/plain", "x-return-format": "text"})
    except WebError:
        return None
    text = body.decode("utf-8", errors="replace")
    title = ""
    m = re.search(r"^Title:\s*(.+)$", text, re.M)
    if m:
        title = m.group(1).strip()
    text = re.sub(r"^(Title|URL Source|Published Time|Markdown Content):.*$", "", text, flags=re.M)
    text = _tidy(text)
    return Page(url, title or url, text, kind="web", extra={"via": "reader"}) if len(text) > 200 else None


def _read_direct(url: str) -> Page:
    from app.core.tools import documents
    final, ctype, body = fetch(url)
    name = urllib.parse.unquote(urllib.parse.urlsplit(final).path.rsplit("/", 1)[-1]) or final
    if ctype.startswith("image/"):
        return Page(final, name, "", kind="image", data=body, mime=ctype)
    if ctype in documents.DOC_TYPES or documents.kind_from_name(name) in ("pdf", "docx", "pptx", "xlsx"):
        text = documents.extract_text(name, body, ctype)
        return Page(final, name, text, kind=documents.kind_from_name(name) or "doc", mime=ctype)
    raw = body.decode(_charset(body), errors="replace")
    if "html" in ctype or raw.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        title, desc, text = html_to_text(raw)
        if len(text) < 200 and desc:
            text = desc + ("\n\n" + text if text else "")
        return Page(final, title or name, text, kind="web", mime=ctype, extra={"description": desc})
    return Page(final, name, _tidy(raw), kind="text", mime=ctype)


def _charset(body: bytes) -> str:
    m = re.search(rb'charset=["\']?([\w-]+)', body[:2000], re.I)
    return m.group(1).decode() if m else "utf-8"


# ------------------------------------------------------------------ news
def news(query: str = "", lang: str = "en", country: str = "NG", limit: int = 8) -> list[Source]:
    """Live headlines from Google News (any topic, any language), BBC as a backup."""
    hl = f"{lang}-{country}" if lang == "en" else lang
    params = {"hl": hl, "gl": country, "ceid": f"{country}:{lang}"}
    if query.strip().lower() in ("world", "the world", "global", "worldwide", "international"):
        try:
            items = _rss("https://news.google.com/rss/headlines/section/topic/WORLD?" + urllib.parse.urlencode(params), limit)
            if items:
                return items
        except WebError:
            pass
        query = ""
    if query.strip():
        params["q"] = query.strip() + " when:7d"
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)
    else:
        url = "https://news.google.com/rss?" + urllib.parse.urlencode(params)
    try:
        items = _rss(url, limit)
        if items:
            return items
    except WebError:
        pass
    feed = "https://feeds.bbci.co.uk/news/world/rss.xml"
    return _rss(feed, limit, query)


def _rss(url: str, limit: int, filter_query: str = "") -> list[Source]:
    _, _, body = fetch(url, check=False)
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise WebError("The news feed couldn't be read.") from exc
    words = [w for w in re.findall(r"\w{4,}", filter_query.lower())]
    out = []
    for item in root.iter("item"):
        title = _tidy(item.findtext("title") or "")
        desc = _tidy(re.sub(r"<[^>]+>", " ", item.findtext("description") or ""))
        if words and not any(w in (title + desc).lower() for w in words):
            continue
        src = item.find("source")
        date = item.findtext("pubDate") or ""
        try:
            date = parsedate_to_datetime(date).strftime("%a %d %b %Y, %H:%M UTC")
        except (TypeError, ValueError):
            pass
        out.append(Source(title=title, url=item.findtext("link") or "", snippet=desc[:300],
                          source=_tidy(src.text) if src is not None and src.text else "", date=date))
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------------ web search
def wikipedia(query: str, lang: str = "en", limit: int = 3) -> list[Source]:
    base = f"https://{lang}.wikipedia.org"
    _, _, body = fetch(f"{base}/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": limit}), check=False)
    out = []
    for hit in json.loads(body).get("query", {}).get("search", []):
        title = hit["title"]
        snippet = _tidy(re.sub(r"<[^>]+>", "", hit.get("snippet", "")))
        out.append(Source(title=title, url=f"{base}/wiki/{urllib.parse.quote(title.replace(' ', '_'))}",
                          snippet=snippet, source="Wikipedia"))
    return out


def tavily(query: str, limit: int = 6) -> list[Source]:
    key = os.environ.get("TAVILY_API_KEY", "")
    req = urllib.request.Request("https://api.tavily.com/search", method="POST",
                                 data=json.dumps({"query": query, "max_results": limit, "topic": "general"}).encode(),
                                 headers={"content-type": "application/json", "authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode())
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        raise WebError("Web search is unavailable right now.") from exc
    return [Source(title=r.get("title", ""), url=r.get("url", ""), snippet=(r.get("content") or "")[:500],
                   source=urllib.parse.urlsplit(r.get("url", "")).hostname or "") for r in data.get("results", [])]


def search(query: str, lang: str = "en", country: str = "NG") -> list[Source]:
    """Best available web search. Always returns *something* useful or raises WebError."""
    results: list[Source] = []
    if os.environ.get("TAVILY_API_KEY"):
        try:
            results = tavily(query)
        except WebError:
            results = []
    if not results:
        for fn in (lambda: news(query, lang, country, 5), lambda: wikipedia(query, lang if len(lang) == 2 else "en")):
            try:
                results += fn()
            except (WebError, ValueError, KeyError):
                continue
    if not results:
        raise WebError("I couldn't reach any search source right now.")
    return results


def gemini_grounded(question: str, api_key: str, model: str) -> tuple[str, list[Source]]:
    """Google Search grounding via Gemini (paid tier). Returns (answer, sources)."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {"contents": [{"parts": [{"text": question}]}], "tools": [{"google_search": {}}]}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode())
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        raise WebError("Google Search through Gemini isn't available (it needs billing on).") from exc
    cand = (data.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
    chunks = cand.get("groundingMetadata", {}).get("groundingChunks", [])
    return text, [Source(title=c.get("web", {}).get("title", ""), url=c.get("web", {}).get("uri", ""))
                  for c in chunks if c.get("web")]


def format_sources(items: list[Source], max_chars: int = 6000) -> str:
    lines, used = [], 0
    for i, s in enumerate(items, 1):
        line = f"[{i}] {s.title}" + (f" — {s.source}" if s.source else "") + (f" ({s.date})" if s.date else "")
        if s.snippet:
            line += f"\n    {s.snippet}"
        line += f"\n    {s.url}"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)
