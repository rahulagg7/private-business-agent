"""
Pull structured fields out of invoice documents and sanity-check the numbers.

Rule-based parsing runs first (exact, no LLM needed). If it can't find the
invoice number or total, e.g. an unfamiliar layout, it asks the local LLM
for JSON instead. Either way the amounts are re-checked in code.

    python extract.py --source ./sample_data
"""
import argparse
import json
import math
import os
import re
from datetime import date, timedelta

from ingest import read_pdf, read_txt

FIELDS = [
    "invoice_number", "vendor", "client", "invoice_date", "due_date", "terms",
    "line_items", "subtotal", "tax_rate", "tax", "total", "status", "payment_date",
]

LLM_PROMPT = """Extract the invoice fields from the text below.
Respond with ONLY a JSON object with these keys (use null if a value is missing):
invoice_number, vendor, client, invoice_date (YYYY-MM-DD), due_date (YYYY-MM-DD),
terms, line_items (list of {{"description", "quantity", "amount"}}), subtotal,
tax_rate (percent number), tax, total, status, payment_date (YYYY-MM-DD).
Amounts must be plain numbers without currency symbols.

Invoice text:
{text}
"""


def _money(s):
    return round(float(s.replace(",", "")), 2)


def _field(pattern, text):
    m = re.search(pattern, text, re.I | re.M)
    return m.group(1).strip() if m else None


def parse_rules(text: str) -> dict:
    inv = {k: None for k in FIELDS}
    inv["invoice_number"] = _field(r"^\s*invoice\s*#\s*(\w+)", text)
    inv["vendor"] = _field(r"^vendor:\s*(.+)$", text)
    inv["client"] = _field(r"^client:\s*(.+)$", text)
    inv["invoice_date"] = _field(r"^date:\s*(\d{4}-\d{2}-\d{2})", text)
    inv["due_date"] = _field(r"^due date:\s*(\d{4}-\d{2}-\d{2})", text)
    inv["terms"] = _field(r"^terms:\s*(.+)$", text)
    inv["status"] = _field(r"^payment status:\s*(\w+)", text)
    inv["payment_date"] = _field(r"^payment date:\s*(\d{4}-\d{2}-\d{2})", text)

    # "1. Standing Desks (x3) ........ $2,100.00"
    items = []
    for m in re.finditer(r"^\s*\d+\.\s+(.+?)\s*\.{2,}\s*\$?([\d,]+\.\d{2})\s*$", text, re.M):
        desc = m.group(1).strip()
        qty = re.search(r"\(x(\d+)\)", desc)
        items.append({
            "description": re.sub(r"\s*\(x\d+\)", "", desc),
            "quantity": int(qty.group(1)) if qty else 1,
            "amount": _money(m.group(2)),
        })
    inv["line_items"] = items

    for key, pattern in [
        ("subtotal", r"^subtotal:\s*\$?([\d,]+\.\d{2})"),
        ("tax", r"^(?:vat|tax|gst)\b[^:\n]*:\s*\$?([\d,]+\.\d{2})"),
        ("total", r"^total(?: due)?:\s*\$?([\d,]+\.\d{2})"),
    ]:
        val = _field(pattern, text)
        inv[key] = _money(val) if val else None

    rate = _field(r"^(?:vat|tax|gst)\s*\((\d+(?:\.\d+)?)%\)", text)
    inv["tax_rate"] = float(rate) if rate else None
    return inv


def _to_number(value):
    """Number from an LLM value like 4788, "4,788.00" or "$4,788.00". None if unclear."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 2) if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    found = re.findall(r"\d[\d.,]*", value)
    if len(found) != 1:
        return None
    digits = found[0].rstrip(".,")
    # anything else (e.g. 1.234,56) is ambiguous, so leave it missing and let check() flag it
    if not re.fullmatch(r"(\d+|\d{1,3}(,\d{3})+)(\.\d+)?", digits):
        return None
    prefix = value[:value.index(found[0])]
    sign = -1 if "-" in prefix or "(" in prefix else 1
    return sign * _money(digits)


def _to_text(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    value = str(value).strip()
    return None if value.lower() in ("", "null", "none", "n/a") else value


def _normalize(data: dict) -> dict:
    """The LLM doesn't always stick to the requested types, so coerce them here."""
    inv = {k: _to_text(data.get(k)) for k in FIELDS}
    for key in ("subtotal", "tax_rate", "tax", "total"):
        inv[key] = _to_number(data.get(key))
    items = data.get("line_items")
    inv["line_items"] = [
        {
            "description": _to_text(i.get("description")),
            "quantity": _to_number(i.get("quantity")),
            "amount": _to_number(i.get("amount")),
        }
        for i in (items if isinstance(items, list) else [])
        if isinstance(i, dict)
    ]
    return inv


def parse_llm(text: str):
    from agent import call_ollama  # only needed for the llm fallback

    raw = call_ollama(LLM_PROMPT.format(text=text), fmt="json")
    if raw == "__NO_LLM__":
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return _normalize(data) if isinstance(data, dict) else None


def check(inv: dict) -> list:
    """Return a list of problems with the numbers/dates. Empty list = all good."""
    issues = []
    items_sum = round(sum(i.get("amount") or 0 for i in inv["line_items"]), 2)
    if inv["line_items"] and inv["subtotal"] is not None and abs(items_sum - inv["subtotal"]) > 0.01:
        issues.append(f"line items add up to {items_sum:.2f}, subtotal says {inv['subtotal']:.2f}")

    if None not in (inv["subtotal"], inv["tax"], inv["total"]):
        expected = round(inv["subtotal"] + inv["tax"], 2)
        if abs(expected - inv["total"]) > 0.01:
            issues.append(f"subtotal + tax = {expected:.2f}, total says {inv['total']:.2f}")

    if None not in (inv["subtotal"], inv["tax"], inv["tax_rate"]):
        expected = round(inv["subtotal"] * inv["tax_rate"] / 100, 2)
        if abs(expected - inv["tax"]) > 0.01:
            issues.append(f"{inv['tax_rate']}% of subtotal is {expected:.2f}, tax says {inv['tax']:.2f}")

    net = re.search(r"net\s*(\d+)", inv["terms"] or "", re.I)
    if net and inv["invoice_date"] and inv["due_date"]:
        try:
            expected = date.fromisoformat(inv["invoice_date"]) + timedelta(days=int(net.group(1)))
            if expected.isoformat() != inv["due_date"]:
                issues.append(f"terms {inv['terms']} imply due {expected}, invoice says {inv['due_date']}")
        except ValueError:
            issues.append("could not read invoice/due date")

    for key in ("invoice_number", "total", "due_date"):
        if not inv[key]:
            issues.append(f"missing {key}")
    return issues


def extract_invoice(text: str, source: str = "", use_llm: bool = True) -> dict:
    inv = parse_rules(text)
    method = "rules"
    if use_llm and (not inv["invoice_number"] or inv["total"] is None):
        llm_inv = parse_llm(text)
        if llm_inv:
            inv, method = llm_inv, "llm"
    inv["source"] = source
    inv["method"] = method
    inv["issues"] = check(inv)
    return inv


def looks_like_invoice(text: str) -> bool:
    return bool(re.search(r"\binvoice\s*(#|no\.?|number)", text[:500], re.I))


def extract_folder(source="./sample_data", use_llm=True) -> list:
    results = []
    for fname in sorted(os.listdir(source)):
        fpath = os.path.join(source, fname)
        if not os.path.isfile(fpath):
            continue
        if fname.lower().endswith(".pdf"):
            text = read_pdf(fpath)
        elif fname.lower().endswith((".txt", ".md")):
            text = read_txt(fpath)
        else:
            continue
        # skip emails/contracts that just mention an invoice
        if looks_like_invoice(text) and not re.match(r"\s*from:", text, re.I):
            results.append(extract_invoice(text, source=fname, use_llm=use_llm))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="./sample_data", help="folder of documents")
    parser.add_argument("--no-llm", action="store_true", help="rule-based parsing only")
    args = parser.parse_args()
    print(json.dumps(extract_folder(args.source, use_llm=not args.no_llm), indent=2))
