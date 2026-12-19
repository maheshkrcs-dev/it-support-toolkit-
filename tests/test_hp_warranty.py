import unittest
from datetime import date, timedelta

import pandas as pd

from python.hp_warranty.HP_Warranty_Extractor import (
    calculate_remaining_days,
    extract_end_date,
    find_laptop_serial_column,
    normalize_header,
    parse_status,
)


class WarrantyHelperTests(unittest.TestCase):
    def test_normalize_header(self):
        self.assertEqual(normalize_header(" HP Serial Number "), "hp serial number")

    def test_laptop_serial_column_wins_over_monitor_serial(self):
        frame = pd.DataFrame(columns=["Laptop Serial No", "Monitor Serial No"])
        self.assertEqual(find_laptop_serial_column(frame), "Laptop Serial No")

    def test_generic_serial_column_is_supported(self):
        frame = pd.DataFrame(columns=["Asset Tag", "Serial Number"])
        self.assertEqual(find_laptop_serial_column(frame), "Serial Number")

    def test_monitor_only_inventory_is_rejected(self):
        frame = pd.DataFrame(columns=["Monitor Serial No"])
        with self.assertRaises(ValueError):
            find_laptop_serial_column(frame)

    def test_expired_warranty_has_zero_remaining(self):
        self.assertEqual(calculate_remaining_days("18 Jan 2020", "Expired"), "0")

    def test_missing_expiry_has_no_remaining_value(self):
        self.assertIsNone(calculate_remaining_days(None, "Active"))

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
