"""Build minimal synthetic PDFs for tests. All text placed in them is fictional.

Each character outside ASCII gets a one-byte code whose glyph is named ``uniXXXX``, so that
pdfminer maps it back to the same character. ``UNMAPPED_GLYPH`` is drawn with a code that
neither the font nor its base encoding defines, which makes pdfminer emit a ``(cid:N)`` token.
"""

from collections.abc import Sequence
from dataclasses import dataclass

PAGE_WIDTH = 595
PAGE_HEIGHT = 842
UNMAPPED_GLYPH = chr(0xE000)  # A private-use character.
CHARACTER_WIDTH = 500  # In thousandths of the font size, for every code.

_FIRST_FREE_CODE = 128
_UNDEFINED_CODE = 0x81  # Not defined in WinAnsiEncoding.


@dataclass(frozen=True)
class Text:
    """One text run. ``y`` is the baseline in points from the bottom of the page.

    Runs with ``in_figure`` are drawn inside one form XObject of their page.
    """

    x: float
    y: float
    text: str
    size: float = 10
    in_figure: bool = False


@dataclass(frozen=True)
class Rule:
    """A filled horizontal rule from ``x0`` to ``x1`` whose bottom edge lies at ``y``."""

    x0: float
    x1: float
    y: float
    thickness: float = 0.6
    in_figure: bool = False


Item = Text | Rule


def build_pdf(pages: Sequence[Sequence[Item]], *, encrypted: bool = False) -> bytes:
    """Return a PDF with one page per item, drawing the runs in the given order."""
    codes = _assign_codes(pages)
    differences = " ".join(
        f"{code} /uni{ord(char):04X}" for char, code in codes.items() if char != UNMAPPED_GLYPH
    )

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",  # The page tree, filled in once the page objects are numbered.
        (
            "<< /Type /Font /Subtype /Type1 /BaseFont /FiktivniFont /FirstChar 0 /LastChar 255 "
            f"/Widths [{' '.join([str(CHARACTER_WIDTH)] * 256)}] /FontDescriptor 4 0 R "
            "/Encoding << /Type /Encoding /BaseEncoding /WinAnsiEncoding "
            f"/Differences [{differences}] >> >>"
        ).encode("ascii"),
        (
            b"<< /Type /FontDescriptor /FontName /FiktivniFont /Flags 32 "
            b"/FontBBox [0 -250 500 750] /ItalicAngle 0 /Ascent 750 /Descent -250 "
            b"/CapHeight 700 /StemV 80 >>"
        ),
    ]
    page_numbers = []
    for runs in pages:
        stream = "".join(_draw(run, codes) for run in runs if not run.in_figure)
        xobjects = ""
        figure = "".join(_draw(run, codes) for run in runs if run.in_figure).encode("ascii")
        if figure:
            objects.append(
                (
                    f"<< /Type /XObject /Subtype /Form /BBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
                    f"/Resources << /Font << /F1 3 0 R >> >> /Length {len(figure)} >>\nstream\n"
                ).encode("ascii")
                + figure
                + b"\nendstream"
            )
            xobjects = f" /XObject << /Fx1 {len(objects)} 0 R >>"
            stream += "q /Fx1 Do Q\n"
        data = stream.encode("ascii")
        objects.append(b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream")
        content_number = len(objects)
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
                f"/Resources << /Font << /F1 3 0 R >>{xobjects} >> "
                f"/Contents {content_number} 0 R >>"
            ).encode("ascii")
        )
        page_numbers.append(len(objects))
    kids = " ".join(f"{number} 0 R" for number in page_numbers)
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_numbers)} >>".encode("ascii")

    trailer_extra = b""
    if encrypted:
        # A standard security handler whose user password is not empty, so reading needs it.
        objects.append(
            b"<< /Filter /Standard /V 1 /R 2 /P -4 /O <"
            + b"11" * 32
            + b"> /U <"
            + b"22" * 32
            + b"> >>"
        )
        trailer_extra = b" /Encrypt %d 0 R /ID [<%s> <%s>]" % (
            len(objects),
            b"33" * 16,
            b"33" * 16,
        )
    return _assemble(objects, trailer_extra)


def _assign_codes(pages: Sequence[Sequence[Item]]) -> dict[str, int]:
    extra = sorted(
        {
            char
            for runs in pages
            for run in runs
            if isinstance(run, Text)
            for char in run.text
            if ord(char) > 126
        }
    )
    free = [code for code in range(_FIRST_FREE_CODE, 256) if code != _UNDEFINED_CODE]
    mapped = [char for char in extra if char != UNMAPPED_GLYPH]
    if len(mapped) > len(free):
        raise ValueError("too many distinct non-ASCII characters for one simple font")
    codes = dict(zip(mapped, free, strict=False))
    codes[UNMAPPED_GLYPH] = _UNDEFINED_CODE
    return codes


def _draw(run: Item, codes: dict[str, int]) -> str:
    if isinstance(run, Rule):
        return f"{run.x0} {run.y} {run.x1 - run.x0} {run.thickness} re f\n"
    data = bytes(codes.get(char, ord(char)) for char in run.text)
    return f"BT /F1 {run.size} Tf 1 0 0 1 {run.x} {run.y} Tm <{data.hex()}> Tj ET\n"


def _assemble(objects: list[bytes], trailer_extra: bytes) -> bytes:
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R" % (len(objects) + 1) + trailer_extra + b" >>\n"
    out += b"startxref\n%d\n%%%%EOF\n" % xref
    return bytes(out)
