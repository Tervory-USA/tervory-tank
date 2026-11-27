from decimal import Decimal
from pathlib import Path

import pytest
from tax_order_report import parse_report

SALE = (Path(__file__).parent / "fixtures/tax_orders/sale.json").read_bytes()


def test_report_preserves_decimal_values_and_accepts_utc_equivalent():
    report = parse_report(SALE)
    assert report.lines[0].quantity == Decimal("1.0000000000000000001")
    assert report.tax_total == Decimal("0.58")
    assert parse_report(SALE.replace(b'00:00:00Z', b'00:00:00+00:00')) == report


@pytest.mark.parametrize("old,new", [
    (b'"kind":', b'"tenant_id":"private","kind":'),
    (b'"ship_to": {', b'"ship_to": {"street":"private",'),
    (b'"line_id":', b'"buyer_name":"private","line_id":'),
    (b'"rate":', b'"email":"private","rate":'),
    (b'"shipping": {', b'"shipping": {"phone":"private",'),
    (b'"order_total":', b'"order_total":"23.10","order_total":'),
    (b'"24.58"', b'24.58'),
    (b'"USD"', b'"ZZZ"'),
    (b'"US"', b'"XX"'),
    (b'00:00:00Z', b'00:00:00-06:00'),
    (b'1.0000000000000000001', b'"1.0"'),
    (b'1.0000000000000000001', b'NaN'),
])
def test_invalid_reports_are_refused_without_echoing_input(old, new):
    assert old in SALE
    with pytest.raises(ValueError, match="^invalid tax order report$") as error:
        parse_report(SALE.replace(old, new))
    assert error.value.__context__ is None
