from pathlib import Path

from pypdf import PdfReader, PdfWriter
from typer.testing import CliRunner

from moneno.pdf_merge import app, merge_pdfs


def make_pdf(path: Path, pages: int = 1) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    with path.open("wb") as fh:
        writer.write(fh)


def test_merge_page_count(tmp_path: Path) -> None:
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    make_pdf(a, 2)
    make_pdf(b, 3)

    out = tmp_path / "merged.pdf"
    results = merge_pdfs([a, b], out)

    assert out.exists()
    assert sum(pages for _, pages in results) == 5
    assert len(PdfReader(str(out)).pages) == 5


def test_refuse_overwrite_without_force(tmp_path: Path) -> None:
    a = tmp_path / "a.pdf"
    make_pdf(a, 1)

    out = tmp_path / "merged.pdf"
    out.write_bytes(b"existing")

    runner = CliRunner()
    result = runner.invoke(app, [str(a), "-o", str(out)])

    assert result.exit_code == 1
    assert out.read_bytes() == b"existing"


def test_force_overwrites(tmp_path: Path) -> None:
    a = tmp_path / "a.pdf"
    make_pdf(a, 1)

    out = tmp_path / "merged.pdf"
    out.write_bytes(b"existing")

    runner = CliRunner()
    result = runner.invoke(app, [str(a), "-o", str(out), "--force"])

    assert result.exit_code == 0
    assert out.read_bytes() != b"existing"
    assert len(PdfReader(str(out)).pages) == 1


# --- unusual and broken input -------------------------------------------------


def _merge(*args: str):
    return CliRunner().invoke(app, list(args))


def _one_line_error(result) -> str:
    """Assert a clean failure (exit 1, no traceback) and return the message."""
    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    return " ".join(result.output.split())


def test_encrypted_pdf_clean_error(tmp_path: Path) -> None:
    enc = tmp_path / "enc.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt("secret")
    with enc.open("wb") as fh:
        writer.write(fh)

    out = tmp_path / "out.pdf"
    msg = _one_line_error(_merge(str(enc), "-o", str(out)))

    assert "password-protected" in msg
    assert not out.exists()


def test_pdf_with_empty_user_password_merges(tmp_path: Path) -> None:
    # Owner-password-only PDFs open without a password, so they should merge.
    enc = tmp_path / "owner_only.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt("", "owner")
    with enc.open("wb") as fh:
        writer.write(fh)

    out = tmp_path / "out.pdf"
    result = _merge(str(enc), "-o", str(out))

    assert result.exit_code == 0, result.output
    assert len(PdfReader(str(out)).pages) == 1


def test_corrupt_pdf_clean_error(tmp_path: Path) -> None:
    good = tmp_path / "good.pdf"
    make_pdf(good, 1)
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.7\ngarbage\n")

    out = tmp_path / "out.pdf"
    msg = _one_line_error(_merge(str(good), str(bad), "-o", str(out)))

    assert "bad.pdf" in msg
    assert not out.exists()


def test_truncated_pdf_clean_error(tmp_path: Path) -> None:
    full = tmp_path / "full.pdf"
    make_pdf(full, 3)
    cut = tmp_path / "cut.pdf"
    cut.write_bytes(full.read_bytes()[:200])

    msg = _one_line_error(_merge(str(cut), "-o", str(tmp_path / "out.pdf")))

    assert "cut.pdf" in msg


def test_failed_merge_leaves_existing_output_untouched(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.7\ngarbage\n")
    out = tmp_path / "out.pdf"
    out.write_bytes(b"previous result")

    _one_line_error(_merge(str(bad), "-o", str(out), "--force"))

    assert out.read_bytes() == b"previous result"
    assert [p.name for p in tmp_path.iterdir() if p.suffix == ".tmp"] == []


def test_output_can_be_one_of_the_inputs(tmp_path: Path) -> None:
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    make_pdf(a, 1)
    make_pdf(b, 2)

    result = _merge(str(a), str(b), "-o", str(b), "--force")

    assert result.exit_code == 0, result.output
    assert len(PdfReader(str(b)).pages) == 3


def test_output_is_input_needs_force(tmp_path: Path) -> None:
    a = tmp_path / "a.pdf"
    make_pdf(a, 2)
    before = a.read_bytes()

    _one_line_error(_merge(str(a), "-o", str(a)))

    assert a.read_bytes() == before


def test_missing_output_directory_clean_error(tmp_path: Path) -> None:
    a = tmp_path / "a.pdf"
    make_pdf(a, 1)

    msg = _one_line_error(_merge(str(a), "-o", str(tmp_path / "nope" / "out.pdf")))

    assert "does not exist" in msg


def test_output_is_directory_clean_error(tmp_path: Path) -> None:
    a = tmp_path / "a.pdf"
    make_pdf(a, 1)
    (tmp_path / "dir").mkdir()

    msg = _one_line_error(_merge(str(a), "-o", str(tmp_path / "dir"), "--force"))

    assert "is a directory" in msg


def test_input_is_directory_clean_error(tmp_path: Path) -> None:
    (tmp_path / "dir").mkdir()

    msg = _one_line_error(_merge(str(tmp_path / "dir"), "-o", str(tmp_path / "out.pdf")))

    assert "not a file" in msg


def test_missing_input_clean_error(tmp_path: Path) -> None:
    msg = _one_line_error(_merge(str(tmp_path / "ghost.pdf"), "-o", str(tmp_path / "o.pdf")))

    assert "not found" in msg


def test_non_pdf_input_clean_error(tmp_path: Path) -> None:
    txt = tmp_path / "notes.pdf"
    txt.write_text("just text")

    msg = _one_line_error(_merge(str(txt), "-o", str(tmp_path / "o.pdf")))

    assert "Not a PDF" in msg


def test_empty_input_file_clean_error(tmp_path: Path) -> None:
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")

    _one_line_error(_merge(str(empty), "-o", str(tmp_path / "o.pdf")))


def test_no_inputs_is_usage_error(tmp_path: Path) -> None:
    result = _merge("-o", str(tmp_path / "o.pdf"))

    assert result.exit_code == 2
    assert not (tmp_path / "o.pdf").exists()


def test_unicode_and_spaces_in_paths(tmp_path: Path) -> None:
    src = tmp_path / "dossier été" / "ünï cödé.pdf"
    src.parent.mkdir()
    make_pdf(src, 2)
    out = tmp_path / "dossier été" / "résultat final.pdf"

    result = _merge(str(src), "-o", str(out))

    assert result.exit_code == 0, result.output
    assert len(PdfReader(str(out)).pages) == 2


def test_brackets_in_file_names_are_shown_verbatim(tmp_path: Path) -> None:
    # Square brackets are console markup; names must not be swallowed.
    src = tmp_path / "report [final].pdf"
    make_pdf(src, 1)
    out = tmp_path / "[bold]merged.pdf"

    result = _merge(str(src), "-o", str(out))

    assert result.exit_code == 0, result.output
    assert "report [final].pdf" in result.output
    assert "[bold]merged.pdf" in result.output


def test_zero_page_pdf_merges(tmp_path: Path) -> None:
    empty = tmp_path / "zero.pdf"
    with empty.open("wb") as fh:
        PdfWriter().write(fh)
    a = tmp_path / "a.pdf"
    make_pdf(a, 2)
    out = tmp_path / "out.pdf"

    result = _merge(str(empty), str(a), "-o", str(out))

    assert result.exit_code == 0, result.output
    assert len(PdfReader(str(out)).pages) == 2
