"""Read the text and an image of every slide in a PDF pitch deck."""
from dataclasses import dataclass
from io import BytesIO
import threading

import pypdfium2 as pdfium
from PIL import Image

MAX_FILE_MB = 50
MAX_SLIDES = 60
MAX_SLIDE_TEXT = 7000
# Base64 adds a third, which keeps a full request below the 20 MB that Gemini accepts.
MAX_IMAGE_BYTES = 13 * 1024 * 1024
IMAGE_STEPS = ((1280, 82), (1280, 60), (1000, 50), (800, 40))
# PDFium is not thread-safe, and uploads are checked while other decks are being read.
PDFIUM = threading.Lock()


@dataclass(frozen=True)
class Slide:
    number: int
    text: str
    image: bytes


def _open(data):
    if len(data) > MAX_FILE_MB * 1024 * 1024:
        raise ValueError(f'The file is larger than {MAX_FILE_MB} MB.')
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError:
        raise ValueError('The file could not be read as a PDF. It may be damaged or password-protected.') from None
    if not 1 <= len(document) <= MAX_SLIDES:
        count = len(document)
        document.close()
        raise ValueError(f'The deck has {count} slides. The limit is {MAX_SLIDES}.' if count else 'The PDF has no slides.')
    return document


def count_slides(data):
    """Check an upload and return its number of slides."""
    with PDFIUM:
        document = _open(data)
        try:
            return len(document)
        finally:
            document.close()


def _jpeg(image, limit):
    for size, quality in IMAGE_STEPS:
        image.thumbnail((size, size), Image.Resampling.LANCZOS)
        output = BytesIO()
        image.save(output, 'JPEG', quality=quality, optimize=True)
        if output.tell() <= limit:
            break
    return output.getvalue()


def _read_page(page, number, limit):
    textpage = page.get_textpage()
    try:
        text = textpage.get_text_range().replace('\x00', '').strip()
    finally:
        textpage.close()
    bitmap = page.render(scale=IMAGE_STEPS[0][0] / max(page.get_size()))
    try:
        image = bitmap.to_pil().convert('RGB')
    finally:
        bitmap.close()
    return Slide(number, text[:MAX_SLIDE_TEXT], _jpeg(image, limit))


def read_slides(data):
    with PDFIUM:
        document = _open(data)
        try:
            limit = MAX_IMAGE_BYTES // len(document)
            slides = []
            for index in range(len(document)):
                page = document[index]
                try:
                    slides.append(_read_page(page, index + 1, limit))
                finally:
                    page.close()
            return slides
        except pdfium.PdfiumError:
            raise ValueError('A slide could not be read. Export the deck to PDF again and retry.') from None
        finally:
            document.close()
