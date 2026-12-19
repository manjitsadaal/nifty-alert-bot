"""Amount and date helpers."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation


def to_paise(value) -> int:
    """Parse '1,234.50', 1234.5, '' or None into integer paise."""
    if value is None:
        return 0
    s = str(value).strip().replace(",", "")
    if s in ("", "-", "nan", "None"):
        return 0
    try:
        return int((Decimal(s) * 100).quantize(Decimal("1")))
    except InvalidOperation:
        raise ValueError(f"Not a valid amount: {value!r}")


def fmt(paise: int) -> str:
    """12345 paise -> '123.45'; uses comma grouping like the bank format."""
    sign = "-" if paise < 0 else ""
    p = abs(paise)
    return f"{sign}{p // 100:,}.{p % 100:02d}"


def fmt_abs(paise: int) -> str:
    return fmt(abs(paise))


def fmt_plain(paise: int) -> str:
    """Amount without thousands separators, as the bank prints the opening balance."""
    p = abs(paise)
    return f"{p // 100}.{p % 100:02d}"


def fmt_bal(paise: int) -> str:
    """Balance with Cr/Dr suffix."""
    return f"{fmt(abs(paise))} {'Cr' if paise >= 0 else 'Dr'}"


DATE_FORMATS = ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%y", "%d/%m/%y", "%d.%m.%Y")


def parse_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip().split(" ")[0]
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    raise ValueError(f"Not a valid date: {value!r}")


def dmy(d) -> str:
    if isinstance(d, str):
        d = parse_date(d)
    return d.strftime("%d-%m-%Y")
