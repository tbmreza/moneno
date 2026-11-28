"""Extract original-quality images from a .docx (a zip of ``word/media/*``)."""

import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

app = typer.Typer()

console = Console()
err_console = Console(stderr=True)

REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
R_EMBED = f"{{{REL_NS}}}embed"
R_ID = f"{{{REL_NS}}}id"

# Characters Windows refuses in file names, plus ASCII control characters.
_UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Default cap on the total uncompressed size of extracted images. A real .docx
# rarely holds more than a few hundred MB of images; a "zip bomb" can claim
# many GB from a tiny file.
DEFAULT_MAX_TOTAL_MB = 1024
_MB = 1024 * 1024
_CHUNK = 1024 * 1024

# Errors zipfile can raise while reading a damaged or unsupported archive member.
_ZIP_READ_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError)


class DocxError(Exception):
    """Expected, user-facing .docx extraction error."""


def _basename(member: str) -> str:
    """Last path component of a zip member, treating ``/`` and ``\\`` alike."""
    return member.replace("\\", "/").rsplit("/", 1)[-1]


def _safe_name(name: str) -> str:
    """Make *name* a valid file name on Windows, macOS and Linux."""
    name = _UNSAFE_CHARS.sub("_", name).rstrip(" .")
    return name or "image"


def _is_media(member: str) -> bool:
    return member.startswith("word/media/") and _basename(member) not in ("", ".", "..")


def _media_members(zf: zipfile.ZipFile) -> list[str]:
    return [name for name in zf.namelist() if _is_media(name)]


def _ordered_members(zf: zipfile.ZipFile, members: list[str]) -> list[str]:
    """Order members by appearance in ``word/document.xml`` (via its rels).

    Media not referenced from the document body (headers, footers, unused
    images) follow in archive-name order so nothing is lost. Raises
    ``ET.ParseError`` if the document or its rels are not valid XML.
    """
    rels_path = "word/_rels/document.xml.rels"
    doc_path = "word/document.xml"
    names = set(zf.namelist())

    rel_map: dict = {}
    if rels_path in names:
        root = ET.fromstring(zf.read(rels_path))
        for rel in root:
            rid = rel.get("Id")
            target = rel.get("Target")
            if not rid or not target or rel.get("TargetMode") == "External":
                continue
            # Targets are relative to word/, or absolute from the package root.
            if target.startswith("/"):
                resolved = posixpath.normpath(target.lstrip("/"))
            else:
                resolved = posixpath.normpath(posixpath.join("word", target))
            rel_map[rid] = resolved

    wanted = set(members)
    ordered: list[str] = []
    seen: set[str] = set()
    if doc_path in names:
        root = ET.fromstring(zf.read(doc_path))
        for el in root.iter():
            rid = el.get(R_EMBED) or el.get(R_ID)
            member = rel_map.get(rid) if rid else None
            if member in wanted and member not in seen:
                ordered.append(member)
                seen.add(member)

    ordered.extend(sorted(wanted - seen))
    return ordered


def _unique(name: str, used: set[str]) -> str:
    """Return *name*, or ``stem_2.ext``, ``stem_3.ext``... if already used.

    Comparison ignores case, since Windows and macOS file systems do.
    """
    candidate = name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    n = 2
    while candidate.casefold() in used:
        candidate = f"{stem}_{n}.{ext}" if dot else f"{stem}_{n}"
        n += 1
    used.add(candidate.casefold())
    return candidate


def extract_images(
    docx: Path,
    out_dir: Path,
    ordered: bool = False,
    on_warning: Callable[[str], None] | None = None,
    max_total_bytes: int | None = DEFAULT_MAX_TOTAL_MB * _MB,
) -> list[tuple[str, int]]:
    """Extract ``word/media/*`` from *docx* into *out_dir*.

    Copies bytes verbatim (no re-encoding). Only the basename of each zip
    member is used (zip-slip safe), made safe for every OS; names that collide
    get a ``_2``, ``_3``... suffix rather than overwriting each other.
    Returns ``[(output_filename, byte_size), ...]``.

    If *ordered* is set but the document XML can't be parsed, images are
    extracted in archive order and *on_warning* is called with a message.

    *max_total_bytes* caps the total uncompressed size written (``None`` for
    no cap). It is checked against the archive's declared sizes before
    anything is written, and enforced again while copying.
    """
    docx = Path(docx)
    out_dir = Path(out_dir)

    if docx.is_dir():
        raise DocxError(f"'{docx}' is a directory, not a .docx file.")
    try:
        zf = zipfile.ZipFile(docx)
    except zipfile.BadZipFile as exc:
        raise DocxError(f"'{docx}' is not a valid .docx (zip) file.") from exc
    except FileNotFoundError as exc:
        raise DocxError(f"Input file not found: {docx}") from exc
    except OSError as exc:
        raise DocxError(f"Could not read '{docx}': {exc.strerror or exc}") from exc

    with zf:
        if "word/document.xml" not in zf.namelist():
            raise DocxError(f"'{docx}' is not a .docx file (missing word/document.xml).")

        members = _media_members(zf)
        if not members:
            raise DocxError(f"'{docx}' contains no images (no word/media/*).")

        if ordered:
            try:
                members = _ordered_members(zf, members)
            except (ET.ParseError, *_ZIP_READ_ERRORS):
                if on_warning:
                    on_warning(
                        "Could not read the document's layout, so images are in "
                        "archive order instead of order of appearance."
                    )

        if max_total_bytes is not None:
            declared = sum(info.file_size for info in zf.infolist() if _is_media(info.filename))
            if declared > max_total_bytes:
                raise DocxError(_too_big(docx, declared, max_total_bytes))

        if out_dir.exists() and not out_dir.is_dir():
            raise DocxError(f"Output path exists and is not a directory: {out_dir}")
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DocxError(f"Could not create '{out_dir}': {exc.strerror or exc}") from exc

        results: list[tuple[str, int]] = []
        used: set[str] = set()
        written_total = 0
        for index, member in enumerate(members, start=1):
            name = _safe_name(_basename(member))
            if ordered:
                name = f"{index:03d}_{name}"
            name = _unique(name, used)
            target = out_dir / name
            size = 0
            try:
                with zf.open(member) as src, target.open("wb") as dst:
                    while chunk := src.read(_CHUNK):
                        size += len(chunk)
                        if max_total_bytes is not None and written_total + size > max_total_bytes:
                            raise DocxError(_too_big(docx, written_total + size, max_total_bytes))
                        dst.write(chunk)
            except DocxError:
                target.unlink(missing_ok=True)
                raise
            except _ZIP_READ_ERRORS as exc:
                target.unlink(missing_ok=True)
                raise DocxError(f"'{docx}' is damaged: could not read {member} ({exc}).") from exc
            except OSError as exc:
                target.unlink(missing_ok=True)
                raise DocxError(f"Could not write '{target}': {exc.strerror or exc}") from exc
            written_total += size
            results.append((name, size))

    return results


def _too_big(docx: Path, size: int, limit: int) -> str:
    return (
        f"'{docx}' holds more than {_fmt_mb(limit)} of images ({_fmt_mb(size)} or more "
        "uncompressed). If you trust this file, raise the limit with --max-size."
    )


def _fmt_mb(n: int) -> str:
    return f"{n / _MB:,.0f} MB" if n >= _MB else f"{n:,} bytes"


def _fail(message: str) -> None:
    err_console.print(f"[red]{escape(message)}[/red]")
    raise typer.Exit(1)


@app.command()
def main(
    docx: Path = typer.Argument(..., help="Path to the .docx file"),
    output: Path = typer.Option(None, "-o", "--output", help="Output directory for images"),
    force: bool = typer.Option(False, "--force", help="Allow writing into a non-empty directory"),
    ordered: bool = typer.Option(
        False, "--ordered", help="Prefix files 001_, 002_... by order of appearance in the document"
    ),
    max_size: int = typer.Option(
        DEFAULT_MAX_TOTAL_MB,
        "--max-size",
        min=0,
        metavar="MB",
        help="Refuse files whose images total more than this many MB uncompressed (0: no limit)",
    ),
) -> None:
    """Extract original-quality images from a .docx file."""
    out_dir = output if output is not None else docx.with_name(docx.stem + "_images")

    if out_dir.exists() and not out_dir.is_dir():
        _fail(f"Output path exists and is not a directory: {out_dir}")
    if out_dir.is_dir() and any(out_dir.iterdir()) and not force:
        _fail(f"Output directory is not empty: {out_dir} (use --force to proceed)")

    def warn(message: str) -> None:
        err_console.print(f"[yellow]{escape(message)}[/yellow]")

    try:
        results = extract_images(
            docx,
            out_dir,
            ordered=ordered,
            on_warning=warn,
            max_total_bytes=max_size * _MB if max_size else None,
        )
    except DocxError as exc:
        _fail(str(exc))

    table = Table(title="Extracted images")
    table.add_column("Name")
    table.add_column("Size", justify="right")
    for name, size in results:
        table.add_row(escape(name), f"{size:,} bytes")
    console.print(table)
    console.print(f"Extracted {len(results)} image(s) to {escape(str(out_dir))}")


if __name__ == "__main__":
    app()
