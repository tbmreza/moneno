import struct
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from moneno.docx_images import DocxError, app, extract_images

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png-bytes"
JPEG = b"\xff\xd8\xff\xe0" + b"fake-jpeg-bytes"

REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def build_docx(path: Path, media: dict, rels: str = "", document: str = "") -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", document)
        if rels:
            zf.writestr("word/_rels/document.xml.rels", rels)
        for name, data in media.items():
            zf.writestr(f"word/media/{name}", data)


def _rels(entries):
    body = "".join(
        f'<Relationship Id="{rid}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
        f'Target="{target}"/>'
        for rid, target in entries
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{REL_NS}">{body}</Relationships>'
    )


def _document(rids):
    parts = []
    for rid in rids:
        parts.append(
            '<w:p><w:r><w:drawing>'
            '<a:blip xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            f'r:embed="{rid}"/>'
            "</w:drawing></w:r></w:p>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(parts)}</w:body></w:document>'
    )


def test_extract_byte_identical(tmp_path: Path) -> None:
    docx = tmp_path / "report.docx"
    build_docx(
        docx,
        {"image1.png": PNG, "image2.jpeg": JPEG},
        rels=_rels([("rId1", "media/image1.png"), ("rId2", "media/image2.jpeg")]),
        document=_document(["rId1", "rId2"]),
    )

    out = tmp_path / "out"
    results = extract_images(docx, out)

    assert (out / "image1.png").read_bytes() == PNG
    assert (out / "image2.jpeg").read_bytes() == JPEG
    assert {name for name, _ in results} == {"image1.png", "image2.jpeg"}


def test_ordered_prefixes(tmp_path: Path) -> None:
    # Reference image2 before image1 so the ordering is observable.
    docx = tmp_path / "report.docx"
    build_docx(
        docx,
        {"image1.png": PNG, "image2.jpeg": JPEG},
        rels=_rels([("rId1", "media/image1.png"), ("rId2", "media/image2.jpeg")]),
        document=_document(["rId2", "rId1"]),
    )

    out = tmp_path / "out"
    extract_images(docx, out, ordered=True)

    assert (out / "001_image2.jpeg").read_bytes() == JPEG
    assert (out / "002_image1.png").read_bytes() == PNG


def test_no_images_exit_1(tmp_path: Path) -> None:
    docx = tmp_path / "empty.docx"
    build_docx(docx, {}, document=_document([]))

    runner = CliRunner()
    result = runner.invoke(app, [str(docx), "-o", str(tmp_path / "out")])

    assert result.exit_code == 1
    assert "no images" in " ".join(result.output.split())


def test_non_zip_exit_1(tmp_path: Path) -> None:
    not_zip = tmp_path / "not.docx"
    not_zip.write_text("this is not a zip")

    runner = CliRunner()
    result = runner.invoke(app, [str(not_zip), "-o", str(tmp_path / "out")])

    assert result.exit_code == 1


def test_non_docx_exit_1(tmp_path: Path) -> None:
    not_docx = tmp_path / "not.docx"
    with zipfile.ZipFile(not_docx, "w") as zf:
        zf.writestr("some/file.txt", "hi")

    runner = CliRunner()
    result = runner.invoke(app, [str(not_docx), "-o", str(tmp_path / "out")])

    assert result.exit_code == 1


def test_nonempty_dir_refusal_and_force(tmp_path: Path) -> None:
    docx = tmp_path / "report.docx"
    build_docx(
        docx,
        {"image1.png": PNG},
        rels=_rels([("rId1", "media/image1.png")]),
        document=_document(["rId1"]),
    )

    out = tmp_path / "out"
    out.mkdir()
    (out / "existing.txt").write_text("keep me")

    runner = CliRunner()
    refused = runner.invoke(app, [str(docx), "-o", str(out)])
    assert refused.exit_code == 1
    assert (out / "existing.txt").read_text() == "keep me"

    forced = runner.invoke(app, [str(docx), "-o", str(out), "--force"])
    assert forced.exit_code == 0
    assert (out / "image1.png").read_bytes() == PNG


# --- unusual and broken input -------------------------------------------------

DOC = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>'


def _raw_docx(path: Path, files: dict) -> None:
    """Write a zip with exactly *files* (name -> bytes/str), no helpers."""
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def _extract(*args: str):
    return CliRunner().invoke(app, list(args))


def _one_line_error(result) -> str:
    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    return " ".join(result.output.split())


def test_duplicate_basenames_are_not_overwritten(tmp_path: Path) -> None:
    docx = tmp_path / "dup.docx"
    _raw_docx(
        docx,
        {"word/document.xml": DOC, "word/media/image1.png": PNG, "word/media/sub/image1.png": JPEG},
    )

    out = tmp_path / "out"
    results = extract_images(docx, out)

    assert len(results) == 2
    assert sorted(p.name for p in out.iterdir()) == ["image1.png", "image1_2.png"]
    assert {p.read_bytes() for p in out.iterdir()} == {PNG, JPEG}


def test_duplicate_basenames_ordered_keeps_both(tmp_path: Path) -> None:
    docx = tmp_path / "dup.docx"
    _raw_docx(
        docx,
        {"word/document.xml": DOC, "word/media/image1.png": PNG, "word/media/sub/image1.png": JPEG},
    )

    out = tmp_path / "out"
    results = extract_images(docx, out, ordered=True)

    assert [name for name, _ in results] == ["001_image1.png", "002_image1.png"]
    assert {p.read_bytes() for p in out.iterdir()} == {PNG, JPEG}


def test_names_differing_only_by_case_get_unique_files(tmp_path: Path) -> None:
    # Windows and macOS treat these as the same file name.
    docx = tmp_path / "case.docx"
    _raw_docx(
        docx,
        {"word/document.xml": DOC, "word/media/Image1.png": PNG, "word/media/image1.PNG": JPEG},
    )

    out = tmp_path / "out"
    names = [name for name, _ in extract_images(docx, out)]

    assert len({n.casefold() for n in names}) == 2
    assert {p.read_bytes() for p in out.iterdir()} == {PNG, JPEG}


def test_zip_slip_members_stay_inside_output(tmp_path: Path) -> None:
    docx = tmp_path / "evil.docx"
    _raw_docx(
        docx,
        {
            "word/document.xml": DOC,
            "word/media/../../../escape.png": PNG,
            "word/media/..\\..\\win_escape.png": JPEG,
            "word/media/..": b"dotdot",
        },
    )

    out = tmp_path / "sandbox" / "out"
    extract_images(docx, out)

    assert sorted(p.name for p in out.iterdir()) == ["escape.png", "win_escape.png"]
    assert not (tmp_path / "escape.png").exists()
    assert not (tmp_path / "win_escape.png").exists()


def test_windows_unsafe_characters_are_replaced(tmp_path: Path) -> None:
    docx = tmp_path / "chars.docx"
    _raw_docx(docx, {"word/document.xml": DOC, 'word/media/a:b*c?"d|.png': PNG})

    out = tmp_path / "out"
    [(name, _)] = extract_images(docx, out)

    assert name == "a_b_c__d_.png"
    assert (out / name).read_bytes() == PNG


def test_ordered_with_malformed_xml_falls_back_with_warning(tmp_path: Path) -> None:
    docx = tmp_path / "badxml.docx"
    _raw_docx(
        docx,
        {
            "word/document.xml": "<not xml",
            "word/_rels/document.xml.rels": "<<<",
            "word/media/b.png": PNG,
            "word/media/a.jpeg": JPEG,
        },
    )

    warnings: list = []
    out = tmp_path / "out"
    results = extract_images(docx, out, ordered=True, on_warning=warnings.append)

    assert len(results) == 2
    assert len(warnings) == 1

    cli = _extract(str(docx), "-o", str(tmp_path / "cli_out"), "--ordered")
    assert cli.exit_code == 0, cli.output
    assert "archive order" in " ".join(cli.output.split())


def test_ordered_ignores_external_image_links(tmp_path: Path) -> None:
    # rId1 links to a web image named x.png; it must not pull the local
    # word/media/x.png to the front.
    rels = (
        f'<Relationships xmlns="{REL_NS}">'
        '<Relationship Id="rId1" Target="https://example.com/x.png" TargetMode="External"/>'
        '<Relationship Id="rId2" Target="media/a.png"/>'
        "</Relationships>"
    )
    docx = tmp_path / "ext.docx"
    _raw_docx(
        docx,
        {
            "word/document.xml": _document(["rId1", "rId2"]),
            "word/_rels/document.xml.rels": rels,
            "word/media/x.png": JPEG,
            "word/media/a.png": PNG,
        },
    )

    results = extract_images(docx, tmp_path / "out", ordered=True)

    assert [name for name, _ in results] == ["001_a.png", "002_x.png"]


def test_ordered_resolves_absolute_rel_targets(tmp_path: Path) -> None:
    docx = tmp_path / "abs.docx"
    build_docx(
        docx,
        {"image1.png": PNG, "image2.jpeg": JPEG},
        rels=_rels([("rId1", "/word/media/image1.png"), ("rId2", "../word/media/image2.jpeg")]),
        document=_document(["rId2", "rId1"]),
    )

    results = extract_images(docx, tmp_path / "out", ordered=True)

    assert [name for name, _ in results] == ["001_image2.jpeg", "002_image1.png"]


def test_input_is_directory_clean_error(tmp_path: Path) -> None:
    (tmp_path / "folder.docx").mkdir()

    msg = _one_line_error(_extract(str(tmp_path / "folder.docx"), "-o", str(tmp_path / "out")))

    assert "directory" in msg


def test_missing_input_clean_error(tmp_path: Path) -> None:
    msg = _one_line_error(_extract(str(tmp_path / "ghost.docx")))

    assert "not found" in msg
    assert not (tmp_path / "ghost_images").exists()


def test_empty_file_clean_error(tmp_path: Path) -> None:
    empty = tmp_path / "empty.docx"
    empty.write_bytes(b"")

    _one_line_error(_extract(str(empty), "-o", str(tmp_path / "out")))


def test_output_is_a_file_clean_error(tmp_path: Path) -> None:
    docx = tmp_path / "report.docx"
    build_docx(docx, {"image1.png": PNG}, document=DOC)
    target = tmp_path / "taken"
    target.write_text("a file")

    msg = _one_line_error(_extract(str(docx), "-o", str(target), "--force"))

    assert "not a directory" in msg
    assert target.read_text() == "a file"


def test_output_under_a_file_clean_error(tmp_path: Path) -> None:
    docx = tmp_path / "report.docx"
    build_docx(docx, {"image1.png": PNG}, document=DOC)
    (tmp_path / "afile").write_text("x")

    _one_line_error(_extract(str(docx), "-o", str(tmp_path / "afile" / "sub")))


def test_damaged_member_clean_error(tmp_path: Path) -> None:
    docx = tmp_path / "crc.docx"
    _raw_docx(docx, {"word/document.xml": DOC, "word/media/image1.png": PNG * 50})
    raw = bytearray(docx.read_bytes())
    # Corrupt the stored image bytes so the CRC check fails on read.
    start = raw.index(PNG)
    raw[start + 20] ^= 0xFF
    docx.write_bytes(bytes(raw))

    msg = _one_line_error(_extract(str(docx), "-o", str(tmp_path / "out")))

    assert "damaged" in msg


def test_unicode_and_spaces_in_paths(tmp_path: Path) -> None:
    docx = tmp_path / "dossier été" / "rapport final ü.docx"
    docx.parent.mkdir()
    build_docx(docx, {"image1.png": PNG}, document=DOC)

    result = _extract(str(docx))

    assert result.exit_code == 0, result.output
    assert (tmp_path / "dossier été" / "rapport final ü_images" / "image1.png").read_bytes() == PNG


def test_brackets_in_names_are_shown_verbatim(tmp_path: Path) -> None:
    docx = tmp_path / "report.docx"
    _raw_docx(docx, {"word/document.xml": DOC, "word/media/[bold]pic.png": PNG})

    result = _extract(str(docx), "-o", str(tmp_path / "out"))

    assert result.exit_code == 0, result.output
    assert "[bold]pic.png" in result.output


# --- size cap (zip bombs) -----------------------------------------------------

MB = 1024 * 1024


def _bomb(path: Path, megabytes: int) -> None:
    """A tiny .docx whose one image inflates to *megabytes* of zeros."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", DOC)
        zf.writestr("word/media/huge.png", b"\0" * (megabytes * MB))


def test_zip_bomb_refused_before_writing(tmp_path: Path) -> None:
    docx = tmp_path / "bomb.docx"
    _bomb(docx, 20)
    assert docx.stat().st_size < 100_000  # tiny on disk

    out = tmp_path / "out"
    with pytest.raises(DocxError, match="--max-size"):
        extract_images(docx, out, max_total_bytes=5 * MB)
    assert not out.exists()


def test_size_cap_counts_all_images_together(tmp_path: Path) -> None:
    docx = tmp_path / "many.docx"
    with zipfile.ZipFile(docx, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", DOC)
        for i in range(4):
            zf.writestr(f"word/media/img{i}.png", b"\0" * (2 * MB))

    with pytest.raises(DocxError):
        extract_images(docx, tmp_path / "out", max_total_bytes=7 * MB)
    assert len(extract_images(docx, tmp_path / "ok", max_total_bytes=8 * MB)) == 4


def test_cli_max_size_flag(tmp_path: Path) -> None:
    docx = tmp_path / "bomb.docx"
    _bomb(docx, 3)

    refused = _extract(str(docx), "-o", str(tmp_path / "a"), "--max-size", "2")
    msg = _one_line_error(refused)
    assert "--max-size" in msg
    assert not (tmp_path / "a").exists()

    raised = _extract(str(docx), "-o", str(tmp_path / "b"), "--max-size", "3")
    assert raised.exit_code == 0, raised.output
    assert (tmp_path / "b" / "huge.png").stat().st_size == 3 * MB

    unlimited = _extract(str(docx), "-o", str(tmp_path / "c"), "--max-size", "0")
    assert unlimited.exit_code == 0, unlimited.output


def test_cli_rejects_negative_max_size(tmp_path: Path) -> None:
    docx = tmp_path / "r.docx"
    build_docx(docx, {"image1.png": PNG}, document=DOC)

    result = _extract(str(docx), "-o", str(tmp_path / "out"), "--max-size", "-1")

    assert result.exit_code == 2


def test_default_cap_allows_normal_documents(tmp_path: Path) -> None:
    docx = tmp_path / "normal.docx"
    _bomb(docx, 5)

    result = _extract(str(docx), "-o", str(tmp_path / "out"))

    assert result.exit_code == 0, result.output


def test_lying_size_header_is_reported_as_damaged(tmp_path: Path) -> None:
    # Claim the image is 10 bytes while it really inflates to 2 MB. zipfile
    # stops at the declared size and fails the CRC check; no partial file.
    docx = tmp_path / "liar.docx"
    _bomb(docx, 2)
    raw = bytearray(docx.read_bytes())
    real = struct.pack("<I", 2 * MB)
    while (i := raw.find(real)) != -1:
        raw[i : i + 4] = struct.pack("<I", 10)
    docx.write_bytes(bytes(raw))

    out = tmp_path / "out"
    msg = _one_line_error(_extract(str(docx), "-o", str(out)))

    assert "damaged" in msg
    assert list(out.iterdir()) == []
