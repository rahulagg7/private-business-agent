"""
QuickBooks and email connectors.

Both are mocked for now. The mock data uses the same field names as the real
APIs (QBO Bill/Invoice objects, Gmail message fields) so agent.py won't need changes
when these are replaced with real calls.
"""
import re
from datetime import date

_MOCK_INVOICES = [
    {
        "Id": "1042",
        "VendorRef": {"name": "Apex Office Supplies LLC"},
        "TotalAmt": 4788.00,
        "Balance": 4788.00,
        "DueDate": "2026-09-13",
        "Status": "Overdue",
    },
    {
        "Id": "1055",
        "VendorRef": {"name": "CloudHost Data Services"},
        "TotalAmt": 1323.00,
        "Balance": 0.00,
        "DueDate": "2026-09-16",
        "Status": "Paid",
    },
]


def get_overdue_invoices():
    today = date.today().isoformat()
    return [
        inv for inv in _MOCK_INVOICES
        if inv["Balance"] > 0 and inv["DueDate"] < today
    ] or [inv for inv in _MOCK_INVOICES if inv["Status"] == "Overdue"]


def get_invoice_by_id(invoice_id: str):
    for inv in _MOCK_INVOICES:
        if inv["Id"] == str(invoice_id):
            return inv
    return None


def get_cash_position_summary():
    total_outstanding = sum(inv["Balance"] for inv in _MOCK_INVOICES)
    return {
        "total_outstanding": total_outstanding,
        "invoice_count_outstanding": sum(1 for i in _MOCK_INVOICES if i["Balance"] > 0),
        "as_of": date.today().isoformat(),
    }

_MOCK_EMAILS = [
    {
        "from": "accounts@apexofficesupplies.com",
        "subject": "Payment reminder - Invoice #1042",
        "date": "2026-09-05",
        "snippet": "Friendly reminder that Invoice #1042 for $4,788.00 is due 2026-09-13.",
    },
    {
        "from": "finance@northwindconsulting.ae",
        "subject": "RE: Payment reminder - Invoice #1042",
        "date": "2026-09-06",
        "snippet": "Requesting extension to 2026-09-20 due to a temporary cash flow gap.",
    },
]


# question words that say nothing about which email is wanted
_STOPWORDS = set("""
a about all an and any anyone are as at be been by can could did do does email emails for from
get got had has have he her him how i in inbox is it its last latest mail me message messages my
of on or our recent recently said say says send sent she show tell that the their them there they
this to us was we were what when where which who why will with wrote you your
""".split())
# too common in business mail to identify an email when a better word matches
_GENERIC = {"invoice", "payment", "reminder"}


def search_emails(question: str, limit: int = 5):
    """Emails matching the words in the question, best match first."""
    words = {w for w in re.findall(r"\w+", question.lower()) if w not in _STOPWORDS and len(w) > 1}
    terms = {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words}
    newest_first = sorted(_MOCK_EMAILS, key=lambda e: e["date"], reverse=True)
    if not terms:
        return newest_first[:limit]  # e.g. "show me my latest emails"

    def score(email, wanted):
        text = f"{email['from']} {email['subject']} {email['snippet']}".lower()
        return sum(bool(re.search(rf"\b{re.escape(t)}", text)) for t in wanted)

    matches = [e for e in newest_first if score(e, terms - _GENERIC)]
    if not matches:
        matches = [e for e in newest_first if score(e, terms)]
    return sorted(matches, key=lambda e: score(e, terms), reverse=True)[:limit]
