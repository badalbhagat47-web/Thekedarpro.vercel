"""
GST Billing, CGST/SGST/IGST Calculation & Reporting Engine for Thekedar Pro ERP.
"""
from typing import Any, Dict, List, Optional, Tuple

from api.security import validate_gstin_strict

INDIAN_STATE_CODES = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan",
    "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh",
    "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura",
    "17": "Meghalaya", "18": "Assam", "19": "West Bengal", "20": "Jharkhand",
    "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "25": "Daman & Diu", "26": "Dadra & Nagar Haveli and Daman & Diu", "27": "Maharashtra",
    "28": "Andhra Pradesh (Old)", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu",
    "34": "Puducherry", "35": "Andaman & Nicobar Islands", "36": "Telangana",
    "37": "Andhra Pradesh", "38": "Ladakh", "97": "Other Territory", "99": "Centre Jurisdiction",
}


def extract_state_code(gstin: Optional[str]) -> Optional[str]:
    if not gstin:
        return None
    clean = str(gstin).strip().upper()
    if len(clean) >= 2 and clean[:2].isdigit():
        return clean[:2]
    return None


def calculate_gst_invoice(
    supplier_gstin: Optional[str],
    buyer_gstin: Optional[str],
    items: List[Dict[str, Any]],
    place_of_supply_code: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """
    Validate GST invoice line items and compute taxable value + CGST/SGST (intra-state)
    or IGST (inter-state). Zero mocked data.
    """
    if not items or not isinstance(items, list):
        return False, {"error": "At least one invoice line item is required."}

    if buyer_gstin:
        ok_b, res_b = validate_gstin_strict(buyer_gstin)
        if not ok_b:
            return False, {"error": f"Invalid buyer GSTIN: {res_b}"}
        buyer_gstin = res_b

    supplier_code = extract_state_code(supplier_gstin) or (str(place_of_supply_code or "07")[:2])
    buyer_code = extract_state_code(buyer_gstin) or (str(place_of_supply_code or supplier_code)[:2])
    is_inter_state = bool(supplier_code and buyer_code and supplier_code != buyer_code)
    supply_type = "INTER_STATE" if is_inter_state else "INTRA_STATE"

    computed_items: List[Dict[str, Any]] = []
    total_taxable = 0.0
    total_cgst = 0.0
    total_sgst = 0.0
    total_igst = 0.0

    for idx, raw in enumerate(items, 1):
        desc = str(raw.get("description") or f"Service Item {idx}").strip()
        qty = float(raw.get("quantity") or 1)
        rate = float(raw.get("unitPrice") or raw.get("rate") or 0)
        discount = float(raw.get("discount") or 0)
        gst_rate = float(raw.get("gstRate") if raw.get("gstRate") is not None else 18)
        if qty <= 0 or rate < 0 or gst_rate < 0 or gst_rate > 28:
            return False, {"error": f"Invalid quantity/rate/GST% on item #{idx}."}

        taxable = round(max(0.0, (qty * rate) - discount), 2)
        tax_amt = round(taxable * (gst_rate / 100.0), 2)
        if is_inter_state:
            cgst = 0.0
            sgst = 0.0
            igst = tax_amt
        else:
            cgst = round(tax_amt / 2.0, 2)
            sgst = round(tax_amt - cgst, 2)
            igst = 0.0

        line_total = round(taxable + cgst + sgst + igst, 2)
        total_taxable = round(total_taxable + taxable, 2)
        total_cgst = round(total_cgst + cgst, 2)
        total_sgst = round(total_sgst + sgst, 2)
        total_igst = round(total_igst + igst, 2)

        computed_items.append({
            "description": desc,
            "hsn": str(raw.get("hsn") or "9954").strip(),
            "quantity": qty,
            "unitPrice": rate,
            "discount": discount,
            "gstRate": gst_rate,
            "taxableAmount": taxable,
            "cgstAmount": cgst,
            "sgstAmount": sgst,
            "igstAmount": igst,
            "lineTotal": line_total,
        })

    grand_total = round(total_taxable + total_cgst + total_sgst + total_igst, 2)
    return True, {
        "supplyType": supply_type,
        "supplierStateCode": supplier_code,
        "placeOfSupply": INDIAN_STATE_CODES.get(buyer_code, f"State {buyer_code}"),
        "taxableAmount": total_taxable,
        "cgstAmount": total_cgst,
        "sgstAmount": total_sgst,
        "igstAmount": total_igst,
        "totalTaxAmount": round(total_cgst + total_sgst + total_igst, 2),
        "totalAmount": grand_total,
        "items": computed_items,
    }


def build_gst_report(invoices: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Summarize B2B/B2C taxable value, CGST, SGST, IGST, paid and outstanding balances."""
    total_taxable = 0.0
    total_cgst = 0.0
    total_sgst = 0.0
    total_igst = 0.0
    total_invoiced = 0.0
    total_paid = 0.0
    b2b_count = 0
    b2c_count = 0

    for inv in invoices:
        taxable = float(inv.get("taxableAmount") or inv.get("taxable_amount") or 0)
        cgst = float(inv.get("cgstAmount") or inv.get("cgst_amount") or 0)
        sgst = float(inv.get("sgstAmount") or inv.get("sgst_amount") or 0)
        igst = float(inv.get("igstAmount") or inv.get("igst_amount") or 0)
        tot = float(inv.get("totalAmount") or inv.get("total_amount") or 0)
        st = str(inv.get("paymentStatus") or inv.get("payment_status") or "UNPAID").upper()

        total_taxable += taxable
        total_cgst += cgst
        total_sgst += sgst
        total_igst += igst
        total_invoiced += tot
        if st == "PAID":
            total_paid += tot
        if inv.get("buyerGstin"):
            b2b_count += 1
        else:
            b2c_count += 1

    return {
        "invoiceCount": len(invoices),
        "b2bCount": b2b_count,
        "b2cCount": b2c_count,
        "totalTaxable": round(total_taxable, 2),
        "totalCgst": round(total_cgst, 2),
        "totalSgst": round(total_sgst, 2),
        "totalIgst": round(total_igst, 2),
        "totalTax": round(total_cgst + total_sgst + total_igst, 2),
        "totalInvoiced": round(total_invoiced, 2),
        "totalPaid": round(total_paid, 2),
        "totalOutstanding": round(max(0.0, total_invoiced - total_paid), 2),
    }
