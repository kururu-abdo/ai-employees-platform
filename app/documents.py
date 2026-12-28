"""Extract a reviewable text preview in a time-limited worker, without storing uploads."""
import io
import os
import re
import subprocess
import sys
import threading
import zipfile
from html.parser import HTMLParser

MAX_FILE = 10 * 1024 * 1024
MAX_TEXT = 48000
_FILES = threading.BoundedSemaphore(2)
IMAGES = "png jpg jpeg webp gif bmp tif tiff".split()
OFFICE = "docx pptx xlsx odt odp ods epub".split()
FORMATS = IMAGES + OFFICE + (
    "pdf xls rtf html htm xml csv tsv txt md markdown json jsonl yaml yml "
    "log ini toml rst vtt srt eml tex").split()


def preview(extension, data):
    if extension not in FORMATS or not data or len(data) > MAX_FILE:
        raise ValueError("invalid")
    if not _FILES.acquire(blocking=False):
        raise ValueError("busy")
    try:
        result = subprocess.run(
            [sys.executable, "-I", os.path.abspath(__file__), extension],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=45, env={k: os.environ[k] for k in
                             ("PATH", "TESSDATA_PREFIX", "LANG", "TMPDIR") if k in os.environ})
        if result.returncode:
            raise ValueError("invalid")
        text = result.stdout.decode("utf-8").strip()
        if not text:
            raise ValueError("empty")
        return {"text": text[:MAX_TEXT], "truncated": len(text) > MAX_TEXT}
    except subprocess.TimeoutExpired:
        raise ValueError("timeout")
    finally:
        _FILES.release()


class PlainHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        if tag in ("br", "p", "div", "tr", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def html_text(text):
    parser = PlainHTML()
    parser.feed(text)
    return " ".join(parser.parts)


def xml(data):
    from defusedxml.ElementTree import fromstring
    return fromstring(data, forbid_dtd=True)


def local(node):
    return node.tag.rsplit("}", 1)[-1]


def office(ext, data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if len(z.filelist) > 2000 or sum(i.file_size for i in z.filelist) > 32000000:
            raise ValueError("archive too large")
        names = z.namelist()
        if ext == "epub":
            for name in names:
                if name.lower().endswith((".html", ".xhtml", ".htm")):
                    yield html_text(z.read(name).decode("utf-8"))
            return
        if ext == "xlsx":
            strings = []
            if "xl/sharedStrings.xml" in names:
                strings = ["".join(x.itertext()) for x in xml(z.read("xl/sharedStrings.xml"))]
            for name in sorted(names):
                if not re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name):
                    continue
                for row in xml(z.read(name)).iter():
                    if local(row) != "row":
                        continue
                    values = []
                    for c in row:
                        v = next(("".join(n.itertext()) for n in c
                                  if local(n) in ("v", "is")), "")
                        values.append(strings[int(v)] if v and c.get("t") == "s" else v)
                    yield " | ".join(values)
            return
        paths = ["content.xml"]
        if ext == "docx":
            paths = ["word/document.xml"]
        elif ext == "pptx":
            paths = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                           key=lambda n: (len(n), n))
        for path in paths:
            for p in xml(z.read(path)).iter():
                if local(p) in ("p", "h"):
                    yield "".join(p.itertext())


def ocr(image):
    buf = io.BytesIO()
    image.thumbnail((2500, 2500))
    image.convert("RGB").save(buf, format="PNG")
    result = subprocess.run(["tesseract", "stdin", "stdout", "-l", "ara+eng"],
                            input=buf.getvalue(), stdout=subprocess.PIPE, timeout=15, check=True)
    return result.stdout.decode("utf-8")


def extract(ext, data):
    if ext in OFFICE:
        yield from office(ext, data)
    elif ext == "pdf":
        import pypdfium2 as pdf
        with pdf.PdfDocument(data) as doc:
            if len(doc) > 150:
                raise ValueError("too many pages")
            for page in doc:
                text = page.get_textpage().get_text_bounded()
                if not text.strip():
                    scale = min(3, 2400 / max(page.get_size()))
                    text = ocr(page.render(scale=scale).to_pil())
                yield text
                page.close()
    elif ext in IMAGES:
        from PIL import Image
        with Image.open(io.BytesIO(data), formats=["PNG","JPEG","WEBP","GIF","BMP","TIFF"]) as image:
            if image.width * image.height > 20000000:
                raise ValueError("image too large")
            yield ocr(image)
    elif ext == "xls":
        import xlrd
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
        for sheet in book.sheets():
            for row in range(sheet.nrows):
                yield " | ".join(map(str, sheet.row_values(row)))
    elif ext == "xml":
        yield " ".join(xml(data).itertext())
    elif ext == "rtf":
        from striprtf.striprtf import rtf_to_text
        yield rtf_to_text(data.decode("latin1"))
    elif ext == "eml":
        from email import policy
        from email.parser import BytesParser
        msg = BytesParser(policy=policy.default).parsebytes(data)
        body = msg.get_body(preferencelist=("plain", "html"))
        if body:
            yield html_text(body.get_content()) if body.get_content_subtype() == "html" else body.get_content()
    else:
        text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        if "\x00" in text:
            raise ValueError("binary")
        yield html_text(text) if ext in ("htm", "html") else text


if __name__ == "__main__":
    if os.name == "posix":
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
        if sys.platform == "linux":
            resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
    result = []
    length = 0
    for part in extract(sys.argv[1], sys.stdin.buffer.read(MAX_FILE + 1)):
        part = part.replace("\x00", "").strip()
        if part:
            result.append(part)
            length += len(part) + 1
            if length > MAX_TEXT + 1:
                break
    sys.stdout.buffer.write("\n".join(result)[:MAX_TEXT+1].encode("utf-8"))
