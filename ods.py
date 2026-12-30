"""Minimal OpenDocument spreadsheet (.ods) reader and writer.

Only the standard library is used. The writer produces files that LibreOffice
Calc opens directly, and the reader also understands files saved back by Calc.
"""
from __future__ import annotations

import io
import math
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

MIMETYPE = "application/vnd.oasis.opendocument.spreadsheet"

NS_OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
NS_STYLE = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"
NS_TEXT = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
NS_TABLE = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
NS_FO = "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
NS_MANIFEST = "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"

OFFICE = f"{{{NS_OFFICE}}}"
STYLE = f"{{{NS_STYLE}}}"
TEXT = f"{{{NS_TEXT}}}"
TABLE = f"{{{NS_TABLE}}}"
FO = f"{{{NS_FO}}}"

TEXT_P = f"{TEXT}p"
TEXT_S = f"{TEXT}s"
TEXT_TAB = f"{TEXT}tab"
TEXT_LINE_BREAK = f"{TEXT}line-break"
TEXT_A = f"{TEXT}a"
OFFICE_ANNOTATION = f"{OFFICE}annotation"
TABLE_TABLE = f"{TABLE}table"
TABLE_ROW = f"{TABLE}table-row"
TABLE_CELL = f"{TABLE}table-cell"
TABLE_COVERED_CELL = f"{TABLE}covered-table-cell"

MAX_REPEAT = 1000


def _xml_safe(value):
    text = str(value)
    return "".join(
        char if char in "\t\n\r" or (ord(char) >= 0x20 and ord(char) not in (0xFFFE, 0xFFFF))
        else ""
        for char in text
    )


def _xml_text(value):
    return escape(_xml_safe(value))


def _xml_attr(value):
    return escape(_xml_safe(value), {'"': "&quot;"})


def _append_text_runs(parts, text):
    """Encode a paragraph preserving runs of spaces and tabs."""
    length = len(text)
    index = 0
    while index < length:
        char = text[index]
        if char == " ":
            end = index
            while end < length and text[end] == " ":
                end += 1
            count = end - index
            if count == 1 and index > 0 and end < length:
                parts.append(" ")
            elif count == 1:
                parts.append("<text:s/>")
            else:
                parts.append(f'<text:s text:c="{count}"/>')
            index = end
        elif char == "\t":
            parts.append("<text:tab/>")
            index += 1
        else:
            parts.append(_xml_text(char))
            index += 1


def _string_paragraphs(text):
    paragraphs = _xml_safe(text).split("\n")
    xml_parts = []
    for paragraph in paragraphs:
        runs = []
        _append_text_runs(runs, paragraph)
        xml_parts.append(f"<text:p>{''.join(runs)}</text:p>")
    return "".join(xml_parts)


def _cell_xml(value, style_name=None):
    style_attr = f' table:style-name="{style_name}"' if style_name else ""
    if value is None:
        return f"<table:table-cell{style_attr}/>"
    if isinstance(value, bool):
        literal = "true" if value else "false"
        display = "VERDADERO" if value else "FALSO"
        return (
            f'<table:table-cell{style_attr} office:value-type="boolean" office:boolean-value="{literal}">'
            f"<text:p>{display}</text:p></table:table-cell>"
        )
    if isinstance(value, int):
        return (
            f'<table:table-cell{style_attr} office:value-type="float" office:value="{value}">'
            f"<text:p>{value}</text:p></table:table-cell>"
        )
    if isinstance(value, float):
        if not math.isfinite(value):
            return _cell_xml(None, style_name)
        literal = repr(value)
        return (
            f'<table:table-cell{style_attr} office:value-type="float" office:value="{_xml_attr(literal)}">'
            f"<text:p>{_xml_text(literal)}</text:p></table:table-cell>"
        )
    text = str(value)
    return (
        f'<table:table-cell{style_attr} office:value-type="string">'
        f"{_string_paragraphs(text)}</table:table-cell>"
    )


def _column_width(rows, column):
    longest = 0
    for row in rows[:120]:
        if column >= len(row) or row[column] is None:
            continue
        text = str(row[column])
        first_line = max((len(line) for line in text.split("\n")), default=0)
        longest = max(longest, min(first_line, 55))
    return max(2.4, min(15.0, longest * 0.21 + 0.7))


def build_ods(sheets):
    """
    Build an ODS byte string.

    Each sheet is a dict with ``name``, ``rows`` (list of lists of values) and
    optionally ``styles`` mapping row indexes to style names
    (``HeaderLabel`` or ``HeaderKey``).
    """
    automatic_styles = [
        '<style:style style:name="HeaderLabel" style:family="table-cell">'
        '<style:table-cell-properties fo:background-color="#dce9f7" fo:padding="0.08cm" '
        'fo:border-bottom="0.5pt solid #b8c4d4"/>'
        '<style:text-properties fo:font-weight="bold" fo:color="#1b3a57"/>'
        "</style:style>",
        '<style:style style:name="HeaderKey" style:family="table-cell">'
        '<style:table-cell-properties fo:background-color="#f2f0e9" fo:padding="0.06cm"/>'
        '<style:text-properties fo:font-size="8pt" fo:color="#6b6f76"/>'
        "</style:style>",
    ]
    table_xml = []
    for sheet_index, sheet in enumerate(sheets):
        name = sheet["name"]
        rows = sheet.get("rows") or []
        styles = sheet.get("styles") or {}
        width = max((len(row) for row in rows), default=0) or 1
        column_names = []
        column_xml = []
        for column in range(width):
            style_name = f"co{sheet_index}_{column}"
            column_names.append(style_name)
            automatic_styles.append(
                f'<style:style style:name="{style_name}" style:family="table-column">'
                f'<style:table-column-properties style:column-width="{_column_width(rows, column):.2f}cm"/>'
                "</style:style>"
            )
            column_xml.append(f'<table:table-column table:style-name="{style_name}"/>')
        rows_xml = []
        for row_index, row in enumerate(rows):
            style_name = styles.get(row_index)
            cells = []
            for column in range(width):
                value = row[column] if column < len(row) else None
                cells.append(_cell_xml(value, style_name))
            rows_xml.append(f"<table:table-row>{''.join(cells)}</table:table-row>")
        table_xml.append(
            f'<table:table table:name="{_xml_attr(name)}">'
            f"{''.join(column_xml)}"
            f"{''.join(rows_xml)}"
            "</table:table>"
        )

    content = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<office:document-content xmlns:office="{NS_OFFICE}" xmlns:style="{NS_STYLE}" '
        f'xmlns:text="{NS_TEXT}" xmlns:table="{NS_TABLE}" xmlns:fo="{NS_FO}" office:version="1.2">'
        f'<office:automatic-styles>{"".join(automatic_styles)}</office:automatic-styles>'
        "<office:body><office:spreadsheet>"
        f"{''.join(table_xml)}"
        "</office:spreadsheet></office:body></office:document-content>"
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<office:document-styles xmlns:office="{NS_OFFICE}" xmlns:style="{NS_STYLE}" '
        f'xmlns:fo="{NS_FO}" office:version="1.2">'
        "<office:styles>"
        '<style:default-style style:family="table-cell">'
        '<style:text-properties fo:font-size="10pt"/>'
        "</style:default-style>"
        "</office:styles></office:document-styles>"
    )
    manifest = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<manifest:manifest xmlns:manifest="{NS_MANIFEST}" manifest:version="1.2">'
        '<manifest:file-entry manifest:full-path="/" manifest:version="1.2" '
        f'manifest:media-type="{MIMETYPE}"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
        "</manifest:manifest>"
    )

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        info = zipfile.ZipInfo("mimetype")
        info.compress_type = zipfile.ZIP_STORED
        archive.writestr(info, MIMETYPE)
        archive.writestr("content.xml", content.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr("styles.xml", styles.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr("META-INF/manifest.xml", manifest.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


def write_ods(path, sheets):
    Path(path).write_bytes(build_ods(sheets))


def _text_content(node):
    parts = [node.text or ""]
    for child in node:
        if child.tag == TEXT_S:
            count_raw = child.get(f"{TEXT}c", "1")
            try:
                count = max(1, int(count_raw))
            except ValueError:
                count = 1
            parts.append(" " * count)
        elif child.tag == TEXT_TAB:
            parts.append("\t")
        elif child.tag == TEXT_LINE_BREAK:
            parts.append("\n")
        elif child.tag == OFFICE_ANNOTATION:
            pass
        else:
            parts.append(_text_content(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _cell_value(cell):
    value_type = cell.get(f"{OFFICE}value-type")
    if value_type in {"float", "percentage", "currency"}:
        raw = cell.get(f"{OFFICE}value")
        if raw is None:
            text = _text_content(cell).strip()
            raw = text.replace(",", ".")
        try:
            if any(marker in raw.lower() for marker in (".", "e")):
                number = float(raw)
                return number if math.isfinite(number) else None
            return int(raw)
        except (TypeError, ValueError):
            return raw
    if value_type == "boolean":
        raw = (cell.get(f"{OFFICE}boolean-value") or "").strip().lower()
        return raw in {"true", "1"}
    if value_type in {"date", "time"}:
        return cell.get(f"{OFFICE}date-value") or cell.get(f"{OFFICE}time-value") or _text_content(cell)
    if value_type == "string":
        paragraphs = [child for child in cell if child.tag == TEXT_P]
        if not paragraphs:
            return ""
        return "\n".join(_text_content(paragraph) for paragraph in paragraphs)
    if value_type is None:
        paragraphs = [child for child in cell if child.tag == TEXT_P]
        if paragraphs:
            return "\n".join(_text_content(paragraph) for paragraph in paragraphs)
        return None
    return _text_content(cell)


def _sheet_rows(table):
    rows = []
    for row_el in table.iter(TABLE_ROW):
        cells = []
        for child in row_el:
            if child.tag not in {TABLE_CELL, TABLE_COVERED_CELL}:
                continue
            repeat_raw = child.get(f"{TABLE}number-columns-repeated", "1")
            try:
                repeat = max(1, min(int(repeat_raw), 10000))
            except ValueError:
                repeat = 1
            value = None if child.tag == TABLE_COVERED_CELL else _cell_value(child)
            cells.extend([value] * repeat)
        while cells and cells[-1] is None:
            cells.pop()
        if not cells:
            continue
        repeat_rows_raw = row_el.get(f"{TABLE}number-rows-repeated", "1")
        try:
            repeat_rows = max(1, min(int(repeat_rows_raw), MAX_REPEAT))
        except ValueError:
            repeat_rows = 1
        for _ in range(repeat_rows):
            rows.append(list(cells))
    return rows


def parse_ods_bytes(data):
    """Return an ordered list of ``(sheet_name, rows)`` pairs."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise ValueError("El archivo no es un ODS válido (ZIP corrupto)") from error
    with archive:
        try:
            content = archive.read("content.xml")
        except KeyError as error:
            raise ValueError("El archivo no es un ODS válido (falta content.xml)") from error
    try:
        root = ET.fromstring(content)
    except ET.ParseError as error:
        raise ValueError(f"El content.xml del ODS no es válido: {error}") from error
    sheets = []
    for table in root.iter(TABLE_TABLE):
        name = table.get(f"{TABLE}name", "")
        sheets.append((name, _sheet_rows(table)))
    if not sheets:
        raise ValueError("El ODS no contiene hojas")
    return sheets


def read_ods(path_or_bytes):
    if isinstance(path_or_bytes, (bytes, bytearray)):
        return parse_ods_bytes(bytes(path_or_bytes))
    return parse_ods_bytes(Path(path_or_bytes).read_bytes())
