import json
import traceback
import unittest
from decimal import Decimal
from pathlib import Path

from app.ingest import normalize as n
from app.ingest.decode import decode_line
from app.ingest.errors import Code, IngestError
from app.ingest.hashing import HASH_FIELDS, content_hash
from app.ingest.schema import PLATFORM_OWNED, TaxChecks, parse_record, warnings_for


def _same(value: str) -> str:
    return value


def _reject(value: str) -> str:
    raise ValueError(value)


CHECKS = TaxChecks(gstin=_same, pan=_same)  # stubs; P4 rules are tested in P4
PARTY = {"type": "party", "source_id": "P1", "name": "Sample Traders"}
INVOICE = {
    "type": "invoice", "source_id": "I1", "party_source_id": "P1", "invoice_number": "S-1",
    "invoice_date": "2026-11-01", "due_date": "2026-12-01", "original_amount": "100.00",
    "pending_amount": "40.00", "status": "partial",
}
PAYMENT = {
    "type": "payment", "source_id": "R1", "party_source_id": "P1", "amount": "60",
    "method": "upi", "received_at": "2026-11-15T10:00:00+05:30",
}


class Base(unittest.TestCase):
    def assertCode(self, code, call, *args, **kwargs):
        with self.assertRaises(IngestError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        return caught.exception


class Normalizers(Base):
    def test_phone_accepted(self):
        for raw in ("9876543210", "09876543210", "919876543210", "+919876543210",
                    "+91 98765 43210"):
            with self.subTest(raw):
                self.assertEqual(n.phone(raw), "+919876543210")
        self.assertEqual(n.phone("9123456789"), "+919123456789")  # 91 is not a prefix here

    def test_phone_rejected(self):
        for raw in ("5876543210", "987654321", "98765432100", "98765-43210", "02025551234",
                    "98765abcde", "\uff19\uff18\uff17\uff16\uff15\uff14\uff13\uff12\uff11\uff10",
                    "+1 9876543210"):
            with self.subTest(raw):
                self.assertCode(Code.PHONE_INVALID, n.phone, raw)
        self.assertCode(Code.BAD_CHARACTERS, n.phone, "987654\x003210")
        self.assertCode(Code.TOO_LONG, n.phone, "9" * 10_000)

    def test_names(self):
        self.assertEqual(n.name("  Sample    Traders "), "Sample Traders")
        self.assertEqual(n.name("\uff21\uff22 Co"), "AB Co")
        marathi = "\u0938\u0941\u0930\u094d\u200d\u092f"  # contains a zero width joiner
        self.assertEqual(n.name(marathi), marathi)
        for raw in ("a\x00b", "a\tb", "a\u202eb", "a\u200bb", "a\ud800", "a\u0378"):
            with self.subTest(ascii(raw)):
                self.assertCode(Code.BAD_CHARACTERS, n.name, raw)
        self.assertCode(Code.TOO_LONG, n.name, "x" * 10_000)
        self.assertCode(Code.TOO_LONG, n.name, "\ufdfa" * 100)
        self.assertCode(Code.EMPTY, n.name, "   ")
        self.assertCode(Code.BAD_WHITESPACE, n.source_id, " A1")

    def test_email(self):
        self.assertEqual(n.email(" A.B@Example.COM "), "a.b@example.com")
        for raw in ("a@b", "a..b@example.com", "a b@example.com", "\u0430@example.com"):
            with self.subTest(ascii(raw)):
                self.assertCode(Code.EMAIL_INVALID, n.email, raw)

    def test_money(self):
        self.assertEqual(str(n.money("5")), "5.00")
        self.assertEqual(n.money("999999999999.99"), n.MAX_MONEY)
        self.assertEqual(n.money(Decimal("1.5")), Decimal("1.50"))
        cases = {
            "1.001": Code.MONEY_PRECISION, "1.000": Code.MONEY_PRECISION,
            "-1": Code.MONEY_NEGATIVE, "-0.00": Code.MONEY_NEGATIVE,
            "1000000000000": Code.MONEY_TOO_LARGE, "1e3": Code.MONEY_INVALID,
            "NaN": Code.MONEY_INVALID, "Infinity": Code.MONEY_INVALID,
            "1,000": Code.MONEY_INVALID, "\uff11": Code.MONEY_INVALID, "": Code.MONEY_INVALID,
        }
        for raw, code in cases.items():
            with self.subTest(ascii(raw)):
                self.assertCode(code, n.money, raw)
        self.assertCode(Code.WRONG_TYPE, n.money, 1.5)
        self.assertCode(Code.WRONG_TYPE, n.money, True)
        self.assertCode(Code.MONEY_TOO_LARGE, n.money, 10**5000)
        self.assertCode(Code.MONEY_NOT_POSITIVE, n.money, "0", positive=True)

    def test_dates(self):
        self.assertCode(Code.DATE_INVALID, n.day, "2026-02-30")
        self.assertCode(Code.DATE_INVALID, n.day, "20261101")
        self.assertCode(Code.TIMESTAMP_INVALID, n.timestamp, "2026-11-15T10:00:00")


class Decoding(Base):
    def test_hostile_lines(self):
        self.assertCode(Code.DUPLICATE_KEY, decode_line, '{"a":1,"a":2}')
        self.assertCode(Code.INVALID_JSON, decode_line, '{"a":NaN}')
        self.assertCode(Code.INVALID_JSON, decode_line, "[" * 60_000)
        self.assertCode(Code.INVALID_JSON, decode_line, '{"a":' + "9" * 5000 + "}")
        self.assertCode(Code.LINE_TOO_LONG, decode_line, " " * 70_000)

    def test_json_numbers(self):
        line = json.dumps(INVOICE).replace('"100.00"', "100.10")
        self.assertEqual(parse_record(decode_line(line), CHECKS).original_amount,
                         Decimal("100.10"))
        line = json.dumps(INVOICE).replace('"100.00"', "1e3")
        self.assertCode(Code.MONEY_INVALID, parse_record, decode_line(line), CHECKS)
        self.assertCode(Code.WRONG_TYPE, parse_record,
                        decode_line('{"type":"party","source_id":1.5,"name":"A"}'), CHECKS)


class Schemas(Base):
    def test_platform_owned_fields_are_refused(self):
        for field in PLATFORM_OWNED:
            with self.subTest(field):
                self.assertCode(Code.PLATFORM_OWNED_FIELD, parse_record,
                                PARTY | {field: True}, CHECKS)

    def test_unknown_key_is_not_echoed(self):
        error = self.assertCode(Code.UNKNOWN_FIELD, parse_record,
                                PARTY | {"9876543210": 1}, CHECKS)
        self.assertNotIn("9876543210", str(error))

    def test_errors_never_carry_values(self):
        secret = "secret-value"
        checks = TaxChecks(gstin=_reject, pan=_reject)
        cases = [PARTY | {"email": secret}, PARTY | {"gstin": secret},
                 INVOICE | {"invoice_date": "2026-13-99"}]
        for data in cases:
            try:
                parse_record(data, checks)
                self.fail("accepted")
            except IngestError:
                trace = traceback.format_exc()
                self.assertNotIn(f"ValueError: {secret}", trace)
                self.assertNotIn("month must be", trace)

    def test_repr_hides_data(self):
        self.assertNotIn("Sample", repr(parse_record(PARTY, CHECKS)))

    def test_rules(self):
        self.assertCode(Code.MISSING_FIELD, parse_record, {"type": "party"}, CHECKS)
        self.assertCode(Code.PENDING_ABOVE_ORIGINAL, parse_record,
                        INVOICE | {"pending_amount": "100.01"}, CHECKS)
        self.assertCode(Code.VALUE_NOT_ALLOWED, parse_record,
                        INVOICE | {"status": "disputed"}, CHECKS)
        self.assertCode(Code.VALUE_NOT_ALLOWED, parse_record,
                        INVOICE | {"currency": "USD"}, CHECKS)
        self.assertCode(Code.PAN_GSTIN_MISMATCH, parse_record,
                        PARTY | {"gstin": "27AAAAA0000A1Z5", "pan": "BBBBB0000B"}, CHECKS)
        late = parse_record(INVOICE | {"due_date": "2026-10-01"}, CHECKS)
        self.assertEqual(warnings_for(late), ("due_before_issue",))


class Hashing(Base):
    def digest(self, data):
        return content_hash(parse_record(data, CHECKS))

    def test_pinned_value_is_stable_across_versions(self):
        expected = self.digest(PARTY)
        self.assertEqual(
            expected,
            __import__("hashlib").sha256(
                b'[1,"Party",["Sample Traders",null,null,null,null]]').hexdigest())

    def test_key_order_and_equivalent_forms(self):
        self.assertEqual(self.digest(INVOICE),
                         self.digest(dict(reversed(list(INVOICE.items())))))
        self.assertEqual(self.digest(INVOICE), self.digest(INVOICE | {"original_amount": 100}))
        self.assertEqual(self.digest(PAYMENT),
                         self.digest(PAYMENT | {"received_at": "2026-11-15T04:30:00Z"}))

    def test_every_source_field_changes_the_hash(self):
        changes = [
            (PARTY, {"name": "Other", "phone": "9876543210", "email": "a@example.com",
                     "gstin": "X", "credit_days": 7}),
            (INVOICE, {"party_source_id": "P2", "invoice_number": "S-2",
                       "invoice_date": "2026-11-02", "due_date": "2026-12-02",
                       "original_amount": "101", "pending_amount": "41", "status": "open"}),
            (PAYMENT, {"party_source_id": "P2", "amount": "61", "method": "cash",
                       "received_at": "2026-11-16T10:00:00Z", "external_id": "E",
                       "reference": "R"}),
        ]
        for base, fields in changes:
            covered = set(HASH_FIELDS[type(parse_record(base, CHECKS))]) - {"currency"}
            self.assertEqual(set(fields), covered)
            for field, value in fields.items():
                with self.subTest(field):
                    self.assertNotEqual(self.digest(base), self.digest(base | {field: value}))

    def test_ignored_fields_do_not_change_the_hash(self):
        stamped = PARTY | {"source_updated_at": "2026-12-01T00:00:00Z", "pan": "AAAAA0000A"}
        self.assertEqual(self.digest(PARTY), self.digest(stamped))


class Sample(Base):
    def test_sample_file_parses(self):
        path = Path(__file__).parents[2] / "samples" / "p6_sample.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines():
            parse_record(decode_line(line), CHECKS)


if __name__ == "__main__":
    unittest.main()
