"""
Zero-dependency pure-Python Excel (.xlsx) and PDF report generators for Hostel Reports.
"""
import io
import zipfile
from xml.sax.saxutils import escape

from django.http import HttpResponse


def _col_letter(idx):
    s = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def export_xlsx(filename, title, headers, rows):
    """Build a valid Office Open XML (.xlsx) workbook in memory and return an HttpResponse."""
    sheet_rows = [headers] + [["" if v is None else str(v) for v in row] for row in rows]
    xml_rows = []
    for r_idx, row in enumerate(sheet_rows, start=1):
        cells = []
        for c_idx, val in enumerate(row, start=1):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            style = ' s="1"' if r_idx == 1 else ""
            cells.append(f'<c r="{ref}" t="inlineStr"{style}><is><t>{escape(val)}</t></is></c>')
        xml_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        '</worksheet>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(title[:31] or "Report")}" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE8EFFF"/></patternFill></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="1" borderId="0" xfId="0" applyFont="1" applyFill="1"/></cellXfs>'
        '</styleSheet>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>'
    )
    rels_root = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    rels_wb = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels_root)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_wb)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)

    resp = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


def _pdf_escape(text):
    s = str(text).encode("latin-1", "replace").decode("latin-1")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def export_pdf(filename, title, subtitle, headers, rows):
    """Build a clean multi-page PDF 1.4 tabular report in pure Python."""
    col_count = max(len(headers), 1)
    max_chars = max(10, int(102 / col_count))

    def fmt_row(vals):
        parts = []
        for v in vals:
            txt = "" if v is None else str(v).replace("\n", " ")
            if len(txt) > max_chars:
                txt = txt[: max_chars - 1] + "."
            parts.append(txt.ljust(max_chars))
        return " ".join(parts)

    lines = [fmt_row(headers), "-" * min(115, (max_chars + 1) * col_count)]
    for row in rows:
        lines.append(fmt_row(row))
    if not rows:
        lines.append("No records found for selected filters.")

    lines_per_page = 46
    chunks = [lines[i : i + lines_per_page] for i in range(0, len(lines), lines_per_page)] or [[]]

    objects = []
    # Object 1: Catalog, 2: Pages, 3: Font (Courier for aligned columns), 4: Font Bold (Helvetica-Bold)
    objects.append(b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n")
    objects.append(b"")  # placeholder for Pages
    objects.append(b"3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Courier >> endobj\n")
    objects.append(b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> endobj\n")

    page_ids = []
    next_id = 5
    for p_idx, chunk in enumerate(chunks, start=1):
        stream_cmds = [
            "BT",
            "/F2 13 Tf",
            "36 560 Td",
            f"({_pdf_escape(title)}) Tj",
            "0 -16 Td",
            "/F1 9 Tf",
            f"({_pdf_escape(subtitle)} | Page {p_idx}/{len(chunks)}) Tj",
            "0 -20 Td",
            "/F1 8 Tf",
        ]
        for line in chunk:
            stream_cmds.append(f"({_pdf_escape(line)}) Tj")
            stream_cmds.append("0 -11 Td")
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1", "replace")

        content_id = next_id
        page_id = next_id + 1
        next_id += 2
        objects.append(
            f"{content_id} 0 obj << /Length {len(stream_bytes)} >> stream\n".encode()
            + stream_bytes
            + b"\nendstream endobj\n"
        )
        objects.append(
            f"{page_id} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >> endobj\n".encode()
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[1] = f"2 0 obj << /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >> endobj\n".encode()

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for obj in objects:
        offsets.append(out.tell())
        out.write(obj)
    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF".encode())

    resp = HttpResponse(out.getvalue(), content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


def export_receipt_pdf(payment, hostel_fee=None):
    """Generate a downloadable PDF receipt for a hostel fee payment."""
    inv = payment.invoice
    stu = inv.student
    alloc = hostel_fee.allocation if hostel_fee else None
    lines = [
        f"Receipt No       : {payment.receipt_no or payment.pk}",
        f"Payment Date     : {(payment.paid_at or payment.created_at).strftime('%d %b %Y %H:%M')}",
        f"Invoice No       : {inv.invoice_no}" + (f" / {hostel_fee.fee_no}" if hostel_fee else ""),
        f"Student          : {stu.user.display_name} ({stu.roll_no})",
        f"Course           : {stu.course.name}",
    ]
    if alloc:
        lines.append(
            f"Hostel / Room    : {alloc.hostel.name} · {alloc.room.block.name} · "
            f"Room {alloc.room.room_number} ({alloc.room.get_room_type_display()})"
        )
        lines.append(f"Joining Date     : {alloc.joining_date.strftime('%d %b %Y')} | Monthly Fee: INR {alloc.monthly_fee}")
    if hostel_fee:
        lines.append(f"Billing Period   : {hostel_fee.billing_label}")
    lines.extend([
        "---------------------------------------------------------------",
        f"Payment Method   : {payment.get_method_display()}",
        f"Transaction Ref  : {payment.transaction_id or '-'}",
        f"Amount Paid      : INR {payment.amount:.2f}",
        f"Invoice Net      : INR {inv.net:.2f}",
        f"Total Paid       : INR {inv.paid:.2f}",
        f"Balance Due      : INR {inv.balance:.2f}",
        f"Status           : {inv.status}",
    ])

    stream_cmds = [
        "BT",
        "/F2 15 Tf",
        "48 760 Td",
        "(NCET Autonomous - Hostel Fee Payment Receipt) Tj",
        "0 -18 Td",
        "/F1 9 Tf",
        "(Official Computer-Generated Receipt) Tj",
        "0 -26 Td",
        "/F1 10 Tf",
    ]
    for line in lines:
        stream_cmds.append(f"({_pdf_escape(line)}) Tj")
        stream_cmds.append("0 -16 Td")
    stream_cmds.append("ET")
    stream_bytes = "\n".join(stream_cmds).encode("latin-1", "replace")

    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [5 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Courier >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> endobj\n",
        b"5 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents 6 0 R >> endobj\n",
        f"6 0 obj << /Length {len(stream_bytes)} >> stream\n".encode() + stream_bytes + b"\nendstream endobj\n",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for obj in objects:
        offsets.append(out.tell())
        out.write(obj)
    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF".encode())

    resp = HttpResponse(out.getvalue(), content_type="application/pdf")
    fname = f"receipt_{payment.receipt_no or payment.pk}.pdf"
    resp["Content-Disposition"] = f'attachment; filename="{fname}"'
    return resp
