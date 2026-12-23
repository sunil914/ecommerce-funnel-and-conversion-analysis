from __future__ import annotations

import csv
import importlib.util
import io
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "prepare_tableau_data.py"
PARTS = sorted((ROOT / "data").glob("ecommerce_funnel_clean.csv.gz.part-*"))

spec = importlib.util.spec_from_file_location("prepare_tableau_data", SCRIPT)
if spec is None or spec.loader is None:
    raise RuntimeError(f"Could not load {SCRIPT}")
prepare_tableau_data = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare_tableau_data)


class TableauPreflightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.payload = prepare_tableau_data.reconstruct(PARTS)
        cls.lines = cls.payload.decode("utf-8").splitlines(keepends=True)
        cls.headers = next(csv.reader([cls.lines[0]]))

    def mutate_row(self, row_number: int, updates: dict[str, str]) -> bytes:
        lines = self.lines.copy()
        values = next(csv.reader([lines[row_number]]))
        row = dict(zip(self.headers, values))
        row.update(updates)
        newline = "\r\n" if lines[row_number].endswith("\r\n") else "\n"
        output = io.StringIO(newline="")
        writer = csv.DictWriter(
            output,
            fieldnames=self.headers,
            lineterminator=newline,
        )
        writer.writerow(row)
        lines[row_number] = output.getvalue()
        return "".join(lines).encode("utf-8")

    def test_committed_source_passes_all_preflight_checks(self) -> None:
        totals = prepare_tableau_data.validate(self.payload)
        self.assertEqual(totals["sessions"], 120_000)
        self.assertEqual(totals["months"], 6)
        self.assertEqual(totals["purchases"], 8_181)
        self.assertEqual(totals["discounted_purchases"], 4_462)
        self.assertEqual(totals["revenue"], Decimal("17016599.15"))
        self.assertEqual(totals["average_order_value"], Decimal("2080.01"))

    def test_tampered_multipart_source_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            first_part = PARTS[0].read_bytes()
            tampered = Path(directory) / PARTS[0].name
            tampered.write_bytes(bytes([first_part[0] ^ 1]) + first_part[1:])
            parts = [tampered, *PARTS[1:]]
            with self.assertRaisesRegex(ValueError, "Compressed SHA-256 mismatch"):
                prepare_tableau_data.reconstruct(parts)

    def test_duplicate_session_id_is_rejected(self) -> None:
        first = next(csv.reader([self.lines[1]]))
        duplicate_session = self.mutate_row(
            2,
            {"session_id": first[self.headers.index("session_id")]},
        )
        with self.assertRaisesRegex(ValueError, "Duplicate session_id"):
            prepare_tableau_data.validate(duplicate_session)

    def test_completed_purchase_revenue_drift_is_rejected(self) -> None:
        stream = io.StringIO(self.payload.decode("utf-8"), newline="")
        reader = csv.DictReader(stream)
        for row_number, row in enumerate(reader, start=1):
            if row["purchase_completed_flag"] == "1":
                incorrect_revenue = str(Decimal(row["revenue"]) + Decimal("0.01"))
                mutated = self.mutate_row(
                    row_number,
                    {"revenue": incorrect_revenue},
                )
                break
        else:
            raise AssertionError("Committed source has no completed purchase.")

        with self.assertRaisesRegex(ValueError, "Revenue mismatch on line"):
            prepare_tableau_data.validate(mutated)


if __name__ == "__main__":
    unittest.main(verbosity=2)
