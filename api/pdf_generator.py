"""
Pure-Python A4 PDF 1.4 Generator for Thekedar Pro ERP.
Generates valid PDF binaries for Salary Slips and GST Tax Invoices
with zero external binary dependencies (Vercel serverless safe).
"""
from typing import Any, Dict, List, Tuple


def _pdf_escape(text: Any) -> str:
    s = str(text or "")
    # Replace non-ASCII glyphs cleanly so PDF Helvetica WinAnsiEncoding never corrupts
    s = (
        s.replace("\u20b9", "Rs.")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2022", "*")
    )
    ascii_safe = "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in s)
    return ascii_safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_a4_pdf(commands: List[str]) -> bytes:
    stream_text = "\n".join(commands).encode("latin-1", errors="replace")
    objects: List[bytes] = []

    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n")
    objects.append(
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>\nendobj\n"
    )
    objects.append(b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")
    objects.append(b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n")
    objects.append(
        f"6 0 obj\n<< /Length {len(stream_text)} >>\nstream\n".encode("ascii")
        + stream_text
        + b"\nendstream\nendobj\n"
    )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: List[int] = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def _draw_text(x: int, y: int, text: Any, size: int = 10, bold: bool = False, rgb: Tuple[float, float, float] = (0.06, 0.09, 0.16)) -> str:
    font = "/F2" if bold else "/F1"
    r, g, b = rgb
    return f"BT {r:.3f} {g:.3f} {b:.3f} rg {font} {size} Tf 1 0 0 1 {x} {y} Tm ({_pdf_escape(text)}) Tj ET"


def _draw_rect(x: int, y: int, w: int, h: int, fill_rgb: Tuple[float, float, float]) -> str:
    r, g, b = fill_rgb
    return f"q {r:.3f} {g:.3f} {b:.3f} rg {x} {y} {w} {h} re f Q"


def _draw_line(x1: int, y1: int, x2: int, y2: int, rgb: Tuple[float, float, float] = (0.82, 0.85, 0.90)) -> str:
    r, g, b = rgb
    return f"q {r:.3f} {g:.3f} {b:.3f} RG 0.8 w {x1} {y1} m {x2} {y2} l S Q"


def generate_salary_slip_pdf(company: Dict[str, Any], worker: Dict[str, Any], salary: Dict[str, Any]) -> bytes:
    """Render an A4 corporate Salary Slip PDF document."""
    cmds: List[str] = []
    # Navy header banner
    cmds.append(_draw_rect(0, 742, 595, 100, (0.031, 0.090, 0.169)))
    cmds.append(_draw_text(40, 804, company.get("legalName") or company.get("name") or "THEKEDAR PRO", 16, True, (1, 1, 1)))
    cmds.append(_draw_text(40, 785, company.get("address") or "Official Contractor Workforce Management", 9, False, (0.76, 0.84, 0.96)))
    gst_line = f"GSTIN: {company.get('gstin') or 'N/A'} | Mobile: {company.get('mobile') or ''}"
    cmds.append(_draw_text(40, 768, gst_line, 9, False, (0.22, 0.74, 0.97)))
    cmds.append(_draw_text(420, 804, "SALARY SLIP", 15, True, (0.98, 0.75, 0.14)))
    cmds.append(_draw_text(420, 784, f"Month: {salary.get('monthYear') or ''}", 10, True, (1, 1, 1)))

    # Worker info box
    y = 710
    cmds.append(_draw_rect(40, y - 62, 515, 72, (0.95, 0.97, 0.99)))
    cmds.append(_draw_text(52, y - 4, f"Employee Name: {worker.get('fullName', '')}", 10, True))
    cmds.append(_draw_text(330, y - 4, f"Employee ID: {worker.get('workerId') or worker.get('id', '')}", 10, True))
    cmds.append(_draw_text(52, y - 22, f"Job Role: {worker.get('jobRole', 'Worker')}", 9))
    cmds.append(_draw_text(330, y - 22, f"Department: {worker.get('department', 'General')}", 9))
    cmds.append(_draw_text(52, y - 38, f"Mobile: +91-{worker.get('mobile', '')}", 9))
    cmds.append(_draw_text(330, y - 38, f"Salary Mode: {salary.get('salaryType', 'DAILY')}", 9))
    cmds.append(_draw_text(52, y - 54, f"Payable Days: {salary.get('payableDays', 0)} (Full: {salary.get('fullDaysCount', 0)}, Half: {salary.get('halfDaysCount', 0)}, Hol: {salary.get('companyFixedHolidays', 0)})", 9))

    # Earnings & Deductions table
    y = 615
    cmds.append(_draw_rect(40, y - 20, 515, 22, (0.08, 0.49, 1.0)))
    cmds.append(_draw_text(52, y - 13, "PARTICULARS", 10, True, (1, 1, 1)))
    cmds.append(_draw_text(440, y - 13, "AMOUNT (INR)", 10, True, (1, 1, 1)))

    rows = [
        ("Daily Wage / Base Rate", f"Rs. {float(salary.get('dailyWage', 0)):,.2f}"),
        (f"Base Wage ({salary.get('payableDays', 0)} Payable Days)", f"Rs. {float(salary.get('baseSalaryEarned', 0)):,.2f}"),
        (f"Overtime Pay ({salary.get('totalOtHoursMonth', 0)} hrs)", f"Rs. {float(salary.get('totalOtPay', 0)):,.2f}"),
        ("Bonus / Incentives", f"Rs. {float(salary.get('bonusAmount', 0)):,.2f}"),
        ("Gross Earnings", f"Rs. {float(salary.get('totalGrossSalary', 0)):,.2f}"),
        ("Less: Approved Advances Deducted", f"- Rs. {float(salary.get('totalAdvancesDeducted', 0)):,.2f}"),
        ("Less: Other Deductions", f"- Rs. {float(salary.get('otherDeductions', 0)):,.2f}"),
    ]
    row_y = y - 40
    for label, amt in rows:
        cmds.append(_draw_text(52, row_y, label, 10, "Gross" in label))
        cmds.append(_draw_text(440, row_y, amt, 10, "Gross" in label))
        cmds.append(_draw_line(40, row_y - 8, 555, row_y - 8))
        row_y -= 26

    # Net Pay highlight box
    cmds.append(_draw_rect(40, row_y - 36, 515, 36, (0.031, 0.090, 0.169)))
    cmds.append(_draw_text(52, row_y - 22, "NET PAYABLE SALARY", 12, True, (1, 1, 1)))
    cmds.append(_draw_text(420, row_y - 22, f"Rs. {float(salary.get('netSalary', 0)):,.2f}", 13, True, (0.204, 0.827, 0.600)))

    # Formula & footer
    cmds.append(_draw_text(40, row_y - 68, f"Calculation: {salary.get('formulaExplanation', '')[:92]}", 8, False, (0.35, 0.42, 0.52)))
    cmds.append(_draw_line(40, 95, 220, 95))
    cmds.append(_draw_text(40, 80, "Worker Signature", 9, True))
    cmds.append(_draw_line(360, 95, 555, 95))
    cmds.append(_draw_text(360, 80, "Authorized Signatory & Stamp", 9, True))
    cmds.append(_draw_text(40, 42, "Generated electronically by THEKEDAR PRO ERP", 8, False, (0.45, 0.50, 0.58)))
    return _build_a4_pdf(cmds)


def generate_gst_invoice_pdf(company: Dict[str, Any], client: Dict[str, Any], invoice: Dict[str, Any]) -> bytes:
    """Render an A4 GST Tax Invoice PDF document."""
    cmds: List[str] = []
    cmds.append(_draw_rect(0, 742, 595, 100, (0.031, 0.090, 0.169)))
    cmds.append(_draw_text(40, 804, company.get("legalName") or company.get("name") or "THEKEDAR PRO", 16, True, (1, 1, 1)))
    cmds.append(_draw_text(40, 785, company.get("address") or "", 9, False, (0.76, 0.84, 0.96)))
    cmds.append(_draw_text(40, 768, f"Supplier GSTIN: {company.get('gstin') or 'UNREGISTERED'}", 9, True, (0.22, 0.74, 0.97)))
    cmds.append(_draw_text(400, 804, "TAX INVOICE", 15, True, (0.98, 0.75, 0.14)))
    cmds.append(_draw_text(400, 785, f"Invoice #: {invoice.get('invoiceNumber', '')}", 9, True, (1, 1, 1)))
    cmds.append(_draw_text(400, 768, f"Date: {str(invoice.get('createdAt', ''))[:10]}", 9, False, (0.85, 0.90, 0.98)))

    y = 710
    cmds.append(_draw_rect(40, y - 56, 515, 66, (0.95, 0.97, 0.99)))
    cmds.append(_draw_text(52, y - 4, f"Bill To: {client.get('name', 'Client')}", 10, True))
    cmds.append(_draw_text(330, y - 4, f"Buyer GSTIN: {client.get('gstin') or 'B2C / Unregistered'}", 9, True))
    cmds.append(_draw_text(52, y - 22, f"Email: {client.get('email') or 'N/A'}", 9))
    cmds.append(_draw_text(330, y - 22, f"Mobile: {client.get('mobile') or 'N/A'}", 9))
    cmds.append(_draw_text(52, y - 40, f"Place of Supply: {invoice.get('placeOfSupply') or 'Intra-State'} | Supply Type: {invoice.get('supplyType', 'INTRA_STATE')}", 9))

    y = 625
    cmds.append(_draw_rect(40, y - 20, 515, 22, (0.08, 0.49, 1.0)))
    cmds.append(_draw_text(48, y - 13, "ITEM / DESCRIPTION", 9, True, (1, 1, 1)))
    cmds.append(_draw_text(275, y - 13, "HSN/SAC", 9, True, (1, 1, 1)))
    cmds.append(_draw_text(340, y - 13, "QTY", 9, True, (1, 1, 1)))
    cmds.append(_draw_text(390, y - 13, "GST%", 9, True, (1, 1, 1)))
    cmds.append(_draw_text(465, y - 13, "TAXABLE", 9, True, (1, 1, 1)))

    row_y = y - 38
    for item in (invoice.get("items") or [])[:12]:
        cmds.append(_draw_text(48, row_y, str(item.get("description", "Work"))[:38], 9))
        cmds.append(_draw_text(275, row_y, str(item.get("hsn", "9954")), 9))
        cmds.append(_draw_text(340, row_y, str(item.get("quantity", 1)), 9))
        cmds.append(_draw_text(390, row_y, f"{item.get('gstRate', 18)}%", 9))
        cmds.append(_draw_text(465, row_y, f"Rs. {float(item.get('taxableAmount', 0)):,.2f}", 9))
        cmds.append(_draw_line(40, row_y - 7, 555, row_y - 7))
        row_y -= 22

    # Tax totals breakdown
    row_y -= 10
    totals = [
        ("Total Taxable Value", float(invoice.get("taxableAmount", 0))),
        ("CGST Amount", float(invoice.get("cgstAmount", 0))),
        ("SGST Amount", float(invoice.get("sgstAmount", 0))),
        ("IGST Amount", float(invoice.get("igstAmount", 0))),
    ]
    for lbl, val in totals:
        cmds.append(_draw_text(340, row_y, lbl, 9, True))
        cmds.append(_draw_text(465, row_y, f"Rs. {val:,.2f}", 9))
        row_y -= 18

    cmds.append(_draw_rect(320, row_y - 26, 235, 30, (0.031, 0.090, 0.169)))
    cmds.append(_draw_text(332, row_y - 15, "GRAND TOTAL:", 10, True, (1, 1, 1)))
    cmds.append(_draw_text(455, row_y - 15, f"Rs. {float(invoice.get('totalAmount', 0)):,.2f}", 11, True, (0.204, 0.827, 0.600)))

    cmds.append(_draw_line(360, 95, 555, 95))
    cmds.append(_draw_text(360, 80, "Authorized Signatory", 9, True))
    cmds.append(_draw_text(40, 42, "THEKEDAR PRO ERP - Computer Generated GST Tax Invoice", 8, False, (0.45, 0.50, 0.58)))
    return _build_a4_pdf(cmds)
