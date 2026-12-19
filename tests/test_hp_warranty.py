import unittest
from datetime import date, timedelta

import pandas as pd

from python.hp_warranty.HP_Warranty_Extractor import (
    calculate_remaining_days,
    extract_end_date,
    find_device_serial_column,
    normalize_header,
    parse_status,
)


class WarrantyHelperTests(unittest.TestCase):
    def test_normalize_header(self):
        self.assertEqual(normalize_header(" HP Serial Number "), "hp serial number")

    def test_find_serial_column(self):
        frame = pd.DataFrame(columns=["Asset Tag", "Monitor Serial No"])
        self.assertEqual(find_device_serial_column(frame), "Monitor Serial No")

    def test_find_generic_serial_column(self):
        frame = pd.DataFrame(columns=["Asset", "Serial Number"])
        self.assertEqual(find_device_serial_column(frame), "Serial Number")

    def test_remaining_days_for_future_date(self):
        expiry = (date.today() + timedelta(days=12)).strftime("%d-%m-%Y")
        self.assertEqual(calculate_remaining_days(expiry), "12")

    def test_remaining_days_for_expired_date(self):
        expiry = (date.today() - timedelta(days=2)).strftime("%d-%m-%Y")
        self.assertEqual(calculate_remaining_days(expiry), "0")

    def test_remaining_days_for_invalid_date(self):
        self.assertEqual(calculate_remaining_days("not a date"), "Not Found")

    def test_extract_end_date_after_label(self):
        self.assertEqual(
            extract_end_date("Warranty details\nEnd Date\n18 Jan 2027"),
            "18 Jan 2027",
        )

    def test_parse_status(self):
        self.assertEqual(parse_status("Warranty status: Active"), "Active")
        self.assertEqual(parse_status("Coverage ended"), "Expired")
        self.assertIsNone(parse_status("Warranty information unavailable"))


if __name__ == "__main__":
    unittest.main()
