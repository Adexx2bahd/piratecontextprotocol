"""Small, in-memory Office packages. No desktop application or external reference is opened."""

import asyncio
import base64
import io
import zipfile
from html import escape

import pytest
import test_desktop_shell
from test_desktop import link
from test_desktop_session import named
from test_desktop_shell import BOTH, command, running, view

from pcp import desktop_documents as office
from pcp.desktop_data import DesktopData

folder = test_desktop_shell.folder
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def package(members):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, body in members.items():
            archive.writestr(path, body)
    return data.getvalue()


def workbook():
    return package(
        {
            "xl/workbook.xml": f"""<workbook xmlns:r="{REL}"><sheets>
            <sheet name="Costs" sheetId="1" r:id="w1" />
            <sheet name="Private" sheetId="2" state="veryHidden" r:id="w2" />
            <sheet name="Expenses" sheetId="3" r:id="w3" />
        </sheets></workbook>""",
            "xl/_rels/workbook.xml.rels": f"""<Relationships>
            <Relationship Id="w1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml" />
            <Relationship Id="w2" Type="{REL}/worksheet" Target="/xl/worksheets/sheet2.xml" />
            <Relationship Id="w3" Type="{REL}/worksheet" Target="/xl/worksheets/sheet3.xml" />
            <Relationship Id="xx" Type="{REL}/externalLink" TargetMode="External" Target="https://invalid.example/" />
        </Relationships>""",
            "xl/sharedStrings.xml": "<sst><si><t>Category</t></si><si><r><t>Rail</t></r><r><t>way</t></r></si><si><t>PRIVATE_MARKER</t></si></sst>",
            "xl/worksheets/sheet1.xml": """<worksheet>
            <cols><col min="2" max="2" hidden="1"/></cols>
            <sheetData>
            <row r="1"><c r="A1" t="s"><v>0</v></c>
             <c r="C1" t="inlineStr"><is><t>Amount</t></is></c>
             <c r="D1" t="inlineStr"><is><t>Estimate</t></is></c></row>
            <row r="2"><c r="A2" t="s"><v>1</v></c>
             <c r="B2" t="s"><v>2</v></c><c r="C2"><v>180.25</v></c>
             <c r="D2"><f>PRIVATE_MARKER</f><v>99998</v></c></row>
            <row r="3" hidden="true"><c r="A3" t="s"><v>2</v></c><c r="C3"><v>100</v></c></row>
            <row r="4"><c r="A4" t="inlineStr"><is><t>Hotel 2084</t></is></c>
             <c r="C4"><v>256.75</v></c></row>
            </sheetData>
        </worksheet>""",
            "xl/worksheets/sheet2.xml": "PRIVATE_MARKER",
            "xl/worksheets/sheet3.xml": '<worksheet><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Empty table</t></is></c></row></sheetData></worksheet>',
            "xl/vbaProject.bin": "PRIVATE_MARKER",
        }
    )


def word(n=1):
    return package(
        {
            "word/document.xml": '<w:document xmlns:w="urn:word"><w:body>'
            + "".join(
                f"<w:p><w:r><w:t>{escape('Planning & work ' + str(i))}</w:t></w:r></w:p>"
                for i in range(1, n + 1)
            )
            + "<w:p><w:del><w:r><w:t>PRIVATE_MARKER</w:t></w:r></w:del><w:r><w:rPr><w:vanish/></w:rPr><w:t>PRIVATE_MARKER</w:t></w:r></w:p>"
            + "<w:p><w:r><w:t>Booking confirmed.</w:t></w:r></w:p></w:body></w:document>",
            "word/comments.xml": "PRIVATE_MARKER",
        }
    )


def slides():
    return package(
        {
            "ppt/presentation.xml": f'<p:presentation xmlns:p="urn:p" xmlns:r="{REL}"><p:sldIdLst><p:sldId id="124" r:id="a"/><p:sldId id="125" r:id="b"/><p:sldId id="126" r:id="c"/></p:sldIdLst></p:presentation>',
            "ppt/_rels/presentation.xml.rels": f'<Relationships><Relationship Id="a" Type="{REL}/slide" Target="slides/slide3.xml"/><Relationship Id="b" Type="{REL}/slide" Target="slides/slide1.xml"/><Relationship Id="c" Type="{REL}/slide" Target="slides/slide2.xml"/></Relationships>',
            "ppt/slides/slide1.xml": '<sld show="0"><sp><p><t>PRIVATE_MARKER</t></p></sp></sld>',
            "ppt/slides/slide2.xml": "<sld><sp><p><t>Approved</t></p></sp></sld>",
            "ppt/slides/slide3.xml": '<sld><sp><p><t>Agenda</t></p></sp><sp><cNvPr hidden="1"/><p><t>PRIVATE_MARKER</t></p></sp></sld>',
            "ppt/notesSlides/notesSlide1.xml": "PRIVATE_MARKER",
        }
    )


def test_spreadsheet_visible_rows_shared_strings_and_raw_values():
    result = office.extract(workbook(), "trip.XLSX")
    assert [s.name for s in result.sheets] == ["Costs", "Expenses"]
    assert result.sheets[0].rows == (
        ("Category", "Amount", "Estimate"),
        ("Railway", "180.25", "[formula omitted]"),
        ("Hotel 2084", "256.75", ""),
    )
    assert 'Row 4 · A="Hotel 2084"' in result.text
    for secret in ("99998", "PRIVATE_MARKER", "invalid.example", "Private"):
        assert secret not in result.text


def test_presentation_order_hidden_slide_and_notes():
    text = office.extract(slides(), "Research.pptx").text
    assert text.index("Slide 1\nAgenda") < text.index("Slide 3\nApproved")
    assert "PRIVATE_MARKER" not in text


def test_word_paging_active_and_fixed_copy(desktop_tree_dir):
    source = desktop_tree_dir / "Agenda.docx"
    original = word(360)
    source.write_bytes(original)
    data = DesktopData(desktop_tree_dir / "profile")
    (item,) = data.import_uploads([str(source)])
    source.write_bytes(b"changed")
    (link,) = data.entries([item["id"]])
    assert not data.selected_target(link["node"])
    first = data.view(link["node"])
    assert "Planning & work 1" in str(first) and "Booking confirmed" not in str(first)
    last = data.view(next(row["node"] for row in first["links"] if row["label"] == "NEXT"))
    assert "Booking confirmed" in str(last)
    assert "PRIVATE_MARKER" not in str(last) + str(first)
    binary = data.view(next(row["node"] for row in first["links"] if row["label"].startswith("DOWNLOAD")))
    assert base64.b64decode(binary["data"]) == original


@pytest.mark.parametrize(
    "blob",
    [
        b"broken",
        package({"word/document.xml": "<!DOCTYPE document><document />"}),
        package({"word/document.xml": "<document>" + ("<p>" * 180) + ("</p>" * 180) + "</document>"}),
        package(
            {
                "word/document.xml": "<document><p><r><t>"
                + "X" * (office.MAX_PREVIEW + 1)
                + "</t></r></p></document>"
            }
        ),
        package({"word/document.xml": "<invalid />"}),
        package({"word/document.xml": "<document>" + " " * (office.MAX_XML) + "</document>"}),
    ],
    ids=["broken", "doctype", "depth", "preview", "wrong-format", "size"],
)
def test_failed_previews_are_unavailable(blob):
    with pytest.raises(ValueError, match="Office preview unavailable"):
        office.extract(blob, "Demo.docx")


@BOTH
def test_desktop_terminal_follows_only_issued_sheet_column_and_search_links(folder, transport):
    async def scenario():
        sheet = folder / "Totals.xlsx"
        sheet.write_bytes(workbook_bytes)
        (folder / "Draft.docx").write_bytes(word())
        (folder / "Review.pptx").write_bytes(slides())
        async with running(folder, transport, write=True) as (_, c, _, base):
            root = await view(c, base)
            listing = await view(c, named(root, "BROWSE"))
            preview = await view(c, link(listing, "FILE Totals.xlsx"))
            assert "Railway" in preview.text and "TARGET file" not in preview.text
            titles = await view(c, named(preview, "SHEETS"))
            data = await view(c, named(titles, "SHEET 1"))
            labels = await view(c, named(data, "TABLE COLUMNS"))
            answer = await view(c, named(labels, "STATS 2"))
            assert "SUM 437.00" in answer.text
            refused = await view(c, named(labels, "STATS 3"))
            assert "COMMAND REJECTED" in refused.text and "SAVE REPORT" not in refused.text
            start = await view(c, command(base, "xlsx sum 1 Amount Totals.xlsx"))
            assert "437.00" in start.text
            extracted = await view(c, command(base, "doc Draft.docx | grep -i booking"))
            assert "Booking confirmed." in extracted.text
            query = await view(c, named(root, "SEARCH"))
            for digit in "2084":
                query = await view(c, named(query, "DIGIT " + digit))
            found = await view(c, named(query, "SEARCH TEXT"))
            assert "FILE Folder/Totals.xlsx" in found.text
            assert sheet.read_bytes() == workbook_bytes

    workbook_bytes = workbook()
    # ZIP records include the wall time. Use exactly the same bytes across the comparison.
    asyncio.run(scenario())


def pdf(locked=False):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    doc = PdfWriter()
    for i in range(1, 11):
        page = doc.add_blank_page(150, 100)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        if i == 4:
            continue
        text = "Decision 437 EUR." if i == 10 else f"Event QZ-{i:02}."
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 14 Tf 10 10 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = doc._add_object(stream)
    if locked:
        doc.encrypt("synthetic")
    out = io.BytesIO()
    doc.write(out)
    return out.getvalue()


def visible_archive():
    symlink = zipfile.ZipInfo("shortcut.txt")
    symlink.create_system = 3
    symlink.external_attr = 0o120777 << 16
    return package(
        {
            "Docs/Read me.md": "Fjord\nApproved 437 €\n",
            "Docs/test.csv": "a,b\n1,2",
            "photo.jpg": b"binary",
            ".hidden.txt": "PRIVATE_MARKER",
            "Documents/.private/secret.md": "PRIVATE_MARKER",
            "a/../outside.txt": "PRIVATE_MARKER",
            "/absolute.txt": "PRIVATE_MARKER",
            "Docs/credentials.txt": "PRIVATE_MARKER",
            "Duplicate.md": "PRIVATE_MARKER",
            "duplicate.md": "PRIVATE_MARKER",
            symlink: "PRIVATE_MARKER",
            "Nested.zip": package({"secret.txt": "PRIVATE_MARKER"}),
        }
    )


def test_ordinal_zip_reads_suppress_restricted_names_and_never_follow_or_unpack():
    from pcp.desktop_extract import zip_rows
    from pcp.desktop_formats import CommandError

    archive = visible_archive()
    entries = zip_rows(archive)
    assert len(entries) == 5 and "Docs/Read me.md" in entries[1]
    assert "TEXT" in entries[2] and all("FILE" in row for row in entries[3:])
    assert zip_rows(archive, 1) == ["Fjord", "Approved 437 €"]
    for index in (0, -1, 3, 4, 5):
        with pytest.raises(CommandError):
            zip_rows(archive, index)
    for data in [package({"a.txt": bytes(1024**2 + 1)}), package({"a.txt": b"\0bad"}), b"invalid"]:
        with pytest.raises(CommandError):
            zip_rows(data, 1)


@BOTH
def test_archives_and_pdf_views_are_read_only_scoped_and_paged(folder, transport):
    async def scenario():
        pdf_file, archive = folder / "Signed copy.pdf", folder / "Fjord.zip"
        pdf_file.write_bytes(pdf())
        archive.write_bytes(visible_archive())
        (folder / "Locked.pdf").write_bytes(pdf(locked=True))
        before = {p.name for p in folder.iterdir()}
        async with running(folder, transport) as (_, c, _, base):
            browse = await view(c, named(await view(c, base), "BROWSE"))
            pdf_page = await view(c, link(browse, "FILE Signed copy.pdf"))
            assert "10 pages" in (await view(c, named(pdf_page, "PDF INFO"))).text
            first = await view(c, named(pdf_page, "PDF TEXT"))
            assert "Event QZ-08." in first.text and "COVERAGE PARTIAL" in first.text
            assert "No extractable text." in first.text and "437 EUR" not in first.text
            nxt = await view(c, named(first, "NEXT PDF PAGES"))
            assert "PDF 10/10 · 1 │ Decision 437 EUR." in nxt.text
            result = await view(c, command(base, "pdftotext -f 9 -l 10 'Signed copy.pdf' | grep -i decision"))
            assert "Decision 437 EUR." in result.text and "Event QZ-09." not in result.text
            for bad in [
                "pdftotext -f 1 -l 10 'Signed copy.pdf'",
                "pdftotext Locked.pdf",
                "ziptext 3 Fjord.zip",
                "zipinfo Locked.pdf",
                "pdftotext -f 2 -f 2 'Signed copy.pdf'",
            ]:
                assert "COMMAND REJECTED" in (await view(c, command(base, bad))).text
            item = await view(c, link(browse, "FILE Fjord.zip"))
            files = await view(c, named(item, "ZIP LIST"))
            assert "ZIP ITEM 1" in files.text and "ZIP ITEM 3" not in files.text
            assert "credentials.txt" not in files.text and "shortcut.txt" not in files.text
            assert "Approved 437 €" in (await view(c, named(files, "ZIP ITEM 1"))).text
            second = named(files, "ZIP ITEM 2")
            archive.write_bytes(package({"other.txt": "NEW_CONTENT"}))
            assert (await c.get(second)).status_code == 404
            assert {p.name for p in folder.iterdir()} == before

    asyncio.run(scenario())
