# HP Warranty Extractor

A Python utility for checking HP laptop warranty details from an in-store inventory file.

It reads the laptop serial numbers, checks them on HP Support, and saves the results to a separate output file. The source inventory is not overwritten.

## What it adds

- `Model No`
- `Laptop Warranty` — warranty end date
- `Warranty Status`
- `Warranty Remaining days` — displayed as calendar months and days

The script deliberately selects a laptop serial-number column and ignores monitor/display/screen serial columns. It is not the universal monitor/printer lookup version.

## How it works

- Reads CSV, XLSX or XLSM inventory files.
- Detects common laptop/device serial-number headers, including `Serial Number`.
- Checks two serial numbers per HP multiple-product submission.
- Opens the matching result details to read the end date.
- Uses single-product lookup for unresolved serials.
- Saves progress after each batch and can resume from an existing output file.
- Writes a log alongside the output file.
- Detects temporary HP service-unavailable responses.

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

1. Put your inventory file in this folder.
2. Set `INPUT_FILE` near the top of `HP_Warranty_Extractor.py` to your local filename. The default is `inventory.csv`.
3. Run:

```bash
python HP_Warranty_Extractor.py
```

The output is saved next to the input with `_Warranty` added to the filename.

## Example input

A minimal CSV header can look like this:

```csv
Laptop Serial No,Model,Configuration
```

## Notes

- HP's warranty page can change, so Selenium selectors and page flow may need maintenance.
- A lookup marked `Not Found` should be checked manually on HP Support.
- Remaining coverage is calculated using the computer's local date.
- The script uses HP's public warranty-check page; it does not bypass authentication or access controls.
- Do not commit company inventory files, real serial numbers, exported results or log files. They may contain internal asset information.
- Offline tests cover helper functions. A live browser lookup still needs to be tested on a machine with Chrome and access to HP Support.
