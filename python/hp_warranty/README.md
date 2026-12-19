# HP Warranty Extractor

A small Python utility I use to check warranty details for HP devices from an inventory CSV or Excel file.

It reads serial numbers from the inventory, checks them on HP Support, and writes the results to a separate output file. The input file is not overwritten.

## What it adds

- Model No
- Warranty Expiry Date
- Warranty Status
- Remaining Warranty Days

It can work with serial-number columns for different HP device types, including laptops, desktops, monitors and printers.

## How it works

- Reads CSV, XLSX or XLSM inventory files.
- Looks for a serial-number column from common header names.
- Checks two serial numbers per HP multiple-product submission.
- Tries an individual lookup for serials that could not be resolved in the batch.
- Saves progress after each batch.
- Writes a log alongside the output file.

For an XLSM input, the output is saved as XLSX so the original macro-enabled workbook is not overwritten or silently stripped of macros.

## Requirements

- Python 3.10 or newer
- Google Chrome
- Selenium, pandas and openpyxl (see [requirements.txt](requirements.txt))

Install:

```bash
python -m pip install -r requirements.txt
```

## Run

1. Put your inventory file in this folder, or set an absolute/local path in `INPUT_FILE`.
2. Keep the serial-number column in the inventory. Common names such as `Serial Number`, `Device Serial Number`, `Asset Serial No` and `HP Serial Number` are supported.
3. Run:

```bash
python HP_Warranty_Extractor.py
```

The output is saved next to the input with `_Warranty` added to the filename.

## Example input

Use your own local file. A minimal CSV header looks like this:

```csv
Serial Number,Model,Configuration
```

## Notes

- HP's warranty page can change, so Selenium selectors and page flow may need maintenance.
- A lookup marked `Not Found` should be checked manually on HP Support.
- Remaining days are calculated from the expiry date using the computer's local date.
- The script uses HP's public warranty-check page; it does not bypass authentication or access controls.
- Do not commit company inventory files, real serial numbers, exported results or log files. They may contain internal asset information.
- The script has offline unit tests. A live browser lookup still needs to be tested on a machine with Chrome and access to HP Support.

## Current limitations

The script expects HP's multiple-product form to expose two serial-number fields. It falls back to single-product lookup when needed. HP may update the page without notice.
