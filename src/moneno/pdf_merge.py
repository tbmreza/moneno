"""Merge PDFs into a single file."""

import logging
import os
import tempfile
from pathlib import Path
from typing import List, Sequence, Tuple

import typer
from pypdf import PdfReader, PdfWriter
from pypdf.errors import FileNotDecryptedError, PyPdfError
from rich.console import Console
from rich.markup import escape
from rich.table import Table

app = typer.Typer()

console = Console()
err_console = Console(stderr=True)


class PdfMergeError(Exception):
    """Expected, user-facing merge error."""


def _open(path: Path) -> PdfReader:
    """Open *path* and return a reader whose pages can be read.

    Raises ``PdfMergeError`` for password-protected or unreadable files.
    """
    try:
        reader = PdfReader(str(path))
        # pypdf already tries the empty user password. Touching the pages
        # forces a FileNotDecryptedError now if a real password is needed.
        len(reader.pages)
        return reader
    except FileNotDecryptedError:
        raise PdfMergeError(f"'{path}' is password-protected. Remove the password first.") from None
    except PyPdfError as exc:
        raise PdfMergeError(f"Could not read '{path}' (damaged PDF?): {exc}") from exc
    except OSError as exc:
        raise PdfMergeError(f"Could not read '{path}': {exc.strerror or exc}") from exc
    except Exception as exc:  # pypdf can raise plain KeyError/ValueError on broken files
        raise PdfMergeError(
            f"Could not read '{path}' (damaged PDF?): {type(exc).__name__}: {exc}"
        ) from exc


def _write_atomic(writer: PdfWriter, output: Path) -> None:
    """Write to a temp file next to *output*, then rename over it.

    The output is never left half-written, and it is safe for *output* to be
    one of the inputs (each input is fully read before anything is written).
    """
    fd, tmp_name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=output.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            writer.write(fh)
        os.replace(tmp, output)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def merge_pdfs(inputs: Sequence[Path], output: Path) -> List[Tuple[str, int]]:
    """Merge *inputs* into *output*, in order.

    Returns ``[(filename, page_count), ...]`` for each input. Uses
    ``PdfWriter.append`` (``PdfMerger`` was removed in pypdf 5). Raises
    ``PdfMergeError`` for inputs that can't be read or an output that can't be
    written.
    """
    writer = PdfWriter()
    results: List[Tuple[str, int]] = []
    for raw in inputs:
        path = Path(raw)
        reader = _open(path)
        try:
            writer.append(reader)
        except PyPdfError as exc:
            raise PdfMergeError(f"Could not read '{path}' (damaged PDF?): {exc}") from exc
        except Exception as exc:
            raise PdfMergeError(
                f"Could not read '{path}' (damaged PDF?): {type(exc).__name__}: {exc}"
            ) from exc
        results.append((path.name, len(reader.pages)))

    output = Path(output)
    try:
        _write_atomic(writer, output)
    except OSError as exc:
        raise PdfMergeError(f"Could not write '{output}': {exc.strerror or exc}") from exc
    return results


def _is_pdf(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(5) == b"%PDF-"
    except OSError:
        return False


def _fail(message: str) -> None:
    err_console.print(f"[red]{escape(message)}[/red]")
    raise typer.Exit(1)


@app.command()
def main(
    inputs: List[Path] = typer.Argument(..., help="PDF files to merge, in order"),
    output: Path = typer.Option(Path("merged.pdf"), "-o", "--output", help="Output PDF path"),
    force: bool = typer.Option(False, "--force", help="Overwrite the output file if it exists"),
) -> None:
    """Merge the given PDF files into a single PDF."""
    # pypdf logs low-level parser warnings ("EOF marker not found"); the error
    # we print for a file it can't read is clearer on its own.
    logging.getLogger("pypdf").setLevel(logging.ERROR)

    for path in inputs:
        if not path.exists():
            _fail(f"Input file not found: {path}")
        if not path.is_file():
            _fail(f"Input is not a file: {path}")
        if not _is_pdf(path):
            _fail(f"Not a PDF file: {path}")

    if output.is_dir():
        _fail(f"Output path is a directory: {output}")
    if output.exists() and not force:
        _fail(f"Output file already exists: {output} (use --force to overwrite)")
    parent = output.parent
    if not parent.is_dir():
        _fail(f"Output directory does not exist: {parent}")

    try:
        results = merge_pdfs(inputs, output)
    except PdfMergeError as exc:
        _fail(str(exc))
    total = sum(pages for _, pages in results)

    table = Table(title="Merged PDF")
    table.add_column("File")
    table.add_column("Pages", justify="right")
    for name, pages in results:
        table.add_row(escape(name), str(pages))
    console.print(table)
    console.print(f"[green]Total pages: {total}[/green]")
    console.print(f"Output: {escape(str(output))}")


if __name__ == "__main__":
    app()
