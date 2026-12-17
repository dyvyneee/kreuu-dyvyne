"""Read documents people share: PDF, Word, PowerPoint, Excel, text, CSV, JSON, HTML.

PDF uses `pypdf` (pip install pypdf). Word/PowerPoint/Excel are read straight from their
XML with the standard library, so no extra installs. Images are handled by the AI model
itself (vision), not here.
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile

DOC_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
}
TEXT_EXT = {"txt", "md", "csv", "tsv", "json", "html", "htm", "xml", "py", "js", "ts", "log", "yaml", "yml", "srt"}
IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp"}
MAX_CHARS = 200_000


class DocumentError(ValueError):
    pass


def kind_from_name(name: str) -> str:
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if ext in ("pdf", "docx", "pptx", "xlsx"):
        return ext
    if ext in IMAGE_EXT:
        return "image"
    if ext in TEXT_EXT:
        return "text"
    return ""


def is_image(name: str, mime: str = "") -> bool:
    return mime.startswith("image/") or kind_from_name(name) == "image"


def extract_text(name: str, data: bytes, mime: str = "") -> str:
    kind = DOC_TYPES.get(mime) or kind_from_name(name)
    try:
        if kind == "pdf":
            text = _pdf(data)
        elif kind == "docx":
            text = _office(data, r"word/document\.xml", "w:p")
        elif kind == "pptx":
            text = _pptx(data)
        elif kind == "xlsx":
            text = _xlsx(data)
        elif kind == "text" or mime.startswith("text/") or mime in ("application/json",):
            text = _text(name, data)
        else:
            raise DocumentError(f"I can't read {name or 'that file'} yet. I read PDF, Word, PowerPoint, Excel, "
                                "text and CSV files, plus images.")
    except DocumentError:
        raise
    except Exception as exc:  # corrupt/encrypted files
        raise DocumentError(f"I couldn't open {name}. It may be damaged or password-protected.") from exc
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if not text:
        raise DocumentError(f"{name} has no readable text (it may be a scanned image). "
                            "Send it as a photo and I'll read it that way.")
    return text[:MAX_CHARS]


def _pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise DocumentError("Reading PDFs needs the pypdf package (pip install pypdf).") from exc
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:
            raise DocumentError("That PDF is password-protected.") from exc
    pages = []
    for i, page in enumerate(reader.pages[:300], 1):
        t = (page.extract_text() or "").strip()
        if t:
            pages.append(f"[Page {i}]\n{t}")
    return "\n\n".join(pages)


def _xml_text(xml: str, para_tag: str) -> str:
    xml = re.sub(rf"</{para_tag}>", "\n", xml)
    xml = re.sub(r"<w:tab/>|<a:tab/>", "\t", xml)
    xml = re.sub(r"<w:br/>|<a:br/>", "\n", xml)
    return re.sub(r"<[^>]+>", "", xml)


ZIP_MAX_FILES = 3000              # members in one Office file
ZIP_MAX_MEMBER = 25 * 1024 * 1024  # bytes one part may unpack to
ZIP_MAX_TOTAL = 80 * 1024 * 1024   # bytes everything we read may unpack to
ZIP_MAX_RATIO = 200                # unpacked / packed: real documents are far below this


class _SafeZip(zipfile.ZipFile):
    """A zip that refuses 'zip bombs': a small upload that unpacks to gigabytes."""
    def __init__(self, data: bytes):
        super().__init__(io.BytesIO(data))
        infos = self.infolist()
        if len(infos) > ZIP_MAX_FILES:
            raise ValueError("That file has too many parts to read safely.")
        self._budget = ZIP_MAX_TOTAL

    def read(self, name, pwd=None):
        info = self.getinfo(name)
        if info.file_size > ZIP_MAX_MEMBER or info.file_size > max(info.compress_size, 1) * ZIP_MAX_RATIO \
                or info.file_size > self._budget:
            raise ValueError("That file unpacks to something far too large to read safely.")
        with self.open(info) as f:              # read in pieces, never trusting the size the zip claims
            out = f.read(info.file_size + 1)
        if len(out) > info.file_size:
            raise ValueError("That file looks damaged or unsafe.")
        self._budget -= len(out)
        return out


def _office(data: bytes, pattern: str, para_tag: str) -> str:
    import html
    with _SafeZip(data) as z:
        names = sorted(n for n in z.namelist() if re.fullmatch(pattern, n))
        return html.unescape("\n".join(_xml_text(z.read(n).decode("utf-8", "replace"), para_tag) for n in names))


def _pptx(data: bytes) -> str:
    import html
    with _SafeZip(data) as z:
        slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                        key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1)))
        out = []
        for i, n in enumerate(slides, 1):
            out.append(f"[Slide {i}]\n" + html.unescape(_xml_text(z.read(n).decode("utf-8", "replace"), "a:p")))
        return "\n\n".join(out)


def _xlsx(data: bytes) -> str:
    import html
    with _SafeZip(data) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            xml = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
            shared = [html.unescape(re.sub(r"<[^>]+>", "", si)) for si in re.findall(r"<si>(.*?)</si>", xml, re.S)]
        out = []
        sheets = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        for sn, name in enumerate(sheets, 1):
            xml = z.read(name).decode("utf-8", "replace")
            rows = []
            for row in re.findall(r"<row[^>]*>(.*?)</row>", xml, re.S)[:2000]:
                cells = []
                for attrs, inner in re.findall(r"<c([^>]*)>(.*?)</c>", row, re.S):
                    v = re.search(r"<v>(.*?)</v>", inner, re.S)
                    t = re.search(r"<t[^>]*>(.*?)</t>", inner, re.S)
                    val = v.group(1) if v else (t.group(1) if t else "")
                    if 't="s"' in attrs and val.isdigit() and int(val) < len(shared):
                        val = shared[int(val)]
                    cells.append(html.unescape(val))
                rows.append(" | ".join(cells))
            out.append(f"[Sheet {sn}]\n" + "\n".join(rows))
        return "\n\n".join(out)


def _text(name: str, data: bytes) -> str:
    for enc in ("utf-8", "utf-16", "latin-1"):
        try:
            raw = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if name.lower().endswith((".html", ".htm")):
        from app.core.tools.web import html_to_text
        return html_to_text(raw)[2]
    if name.lower().endswith(".json"):
        try:
            return json.dumps(json.loads(raw), indent=1, ensure_ascii=False)
        except json.JSONDecodeError:
            return raw
    if name.lower().endswith((".csv", ".tsv")):
        rows = list(csv.reader(io.StringIO(raw), delimiter="\t" if name.lower().endswith(".tsv") else ","))
        return "\n".join(" | ".join(r) for r in rows[:5000])
    return raw
