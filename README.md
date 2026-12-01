# pdf-invoice-parser-cli

**Turn a folder of English PDF invoices into a clean CSV and JSON summary in one command.**

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![pypdf](https://img.shields.io/badge/dependency-pypdf-informational)](https://pypi.org/project/pypdf/)
[![MIT License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Works offline](https://img.shields.io/badge/network-not%20required-lightgrey)](#privacy)
[![Pro version](https://img.shields.io/badge/Pro-Expense%20Ledger%20%2412-ff90e8)](https://github.com/lcwhgzsyzc-boop/pdf-invoice-parser-cli/releases)

`invoice_parser.py` scans a folder of PDF invoices and receipts, extracts the invoice number, date, vendor, subtotal, tax, total, and currency with regular expressions, and writes a normalized CSV plus a machine-readable JSON summary.

```bash
pip install pypdf
python invoice_parser.py invoices/ --out-dir reports/november
```

```text
Scanned 3 PDF(s)
Extracted: ok=3 | partial=0 | failed=0
EUR: 1 invoice(s), total 1032.00
GBP: 1 invoice(s), total 58.20
USD: 1 invoice(s), total 1339.20
CSV : reports/november/invoices.csv
JSON: reports/november/summary.json
```

No cloud service, no API keys, no spreadsheets-by-hand. Your PDFs never leave your machine.

---

## Why this exists

If you run a small business, freelance, or handle bookkeeping for a few clients, invoices arrive as PDFs. They all look different:

- One tool prints `Invoice Number: NW-2026-0417`; another prints `Invoice #: BL-88213`.
- Dates appear as `November 3, 2026`, `2026-11-18`, or `03/12/2026`.
- Totals are labelled `Total Amount`, `Amount Due`, `Grand Total`, or just `Total`.
- Currency is a symbol (`$`, `€`, `£`), an ISO code (`USD`, `EUR`, `GBP`), or a sentence at the bottom.

Copying those values into a spreadsheet is slow and error-prone. This CLI gives you a repeatable first pass: extract what it can, mark what it cannot, and keep the original file name attached to every row.

## Features

- **Batch scanning** — process every PDF in a folder, recursively by default.
- **Seven standard fields** — invoice number, date, vendor, subtotal, tax, total, currency.
- **Messy money parsing** — `$1,234.56`, `USD 99.20`, `1.234,56`, `(12.30)`, and `12,50`.
- **Date normalization** — ISO output such as `2026-11-03`, with month-name and slash-date support.
- **Derived totals** — if the total line is missing, subtotal + tax is used and documented in `notes`.
- **Per-document status** — `ok`, `partial`, or `failed`, instead of silently dropping bad files.
- **CSV + JSON output** — open the CSV in Excel or feed the JSON into another script.
- **`--demo` mode** — generates three realistic English PDF invoices, runs extraction, and verifies every expected value.
- **Offline by design** — no telemetry, network calls, or third-party services.

## Requirements

- Python 3.10 or newer (required by current `pypdf` releases).
- `pypdf`: `pip install pypdf`

That is the only third-party package. The demo PDF generator is built into the script, so `--demo` does not need reportlab or any other library.

## Quick start

```bash
git clone https://github.com/lcwhgzsyzc-boop/pdf-invoice-parser-cli
cd pdf-invoice-parser-cli
pip install pypdf
python invoice_parser.py --demo
```

The demo creates:

```text
demo_output/
├── input/
│   ├── northwind_invoice_NW-2026-0417.pdf
│   ├── brightline_invoice_BL-88213.pdf
│   └── harbor_receipt_HP-55120.pdf
├── invoices.csv
└── summary.json
```

It then checks the extracted invoice number, date, vendor, total, and currency against the values used to generate each PDF. A successful run ends with:

```text
[OK] Demo validated: 3/3 invoices match expected values
```

### Parse your own invoices

```bash
python invoice_parser.py /path/to/invoices --out-dir reports/2026-11
```

Scan only the top level of a folder:

```bash
python invoice_parser.py inbox/ --no-recursive
```

## CLI reference

| Argument | Required | Default | Description |
|---|---:|---|---|
| `INPUT` | yes* | current folder | Folder containing PDF invoices or receipts. |
| `--out-dir` | no | `invoice_output` | Folder for `invoices.csv` and `summary.json`. |
| `--demo` | no | off | Generate three demo PDFs, extract, and validate them. |
| `--no-recursive` | no | off | Scan only the top level of `INPUT`. |
| `--quiet` | no | off | Suppress the console summary. |
| `--version` | no | — | Print version and exit. |

\* Not required with `--demo` or when the current folder is intended as the input.

## What gets extracted

| Field | Example labels | Output |
|---|---|---|
| Invoice number | `Invoice Number`, `Invoice No.`, `Invoice #`, `Receipt No`, `Document #` | as printed |
| Date | `Invoice Date`, `Receipt Date`, `Issue Date`, `Date` | ISO `YYYY-MM-DD` when recognized |
| Vendor | `Vendor`, `Seller`, `Merchant`, `Billed By`, `From` | as printed |
| Subtotal | `Subtotal`, `Net Amount`, `Amount Before Tax` | decimal string |
| Tax | `Sales Tax`, `VAT`, `GST`, `Tax` (with optional `(8%)`) | decimal string |
| Total | `Grand Total`, `Total Amount`, `Amount Due`, `Balance Due`, `Total` | decimal string |
| Currency | `Currency: USD`, `USD 1,240.00`, `$1,240.00`, or a dominant ISO code | ISO code when recognized |

The extractor is deliberately conservative. If a field is not found, it is left blank and the document status becomes `partial` or `failed`; it is never invented.

## Output

### `invoices.csv`

| source_file | invoice_number | date | vendor | subtotal | tax | total | currency | status | notes |
|---|---|---|---|---|---|---|---|---|---|
| northwind_invoice_NW-2026-0417.pdf | NW-2026-0417 | 2026-11-03 | Northwind Trading Co. | 1240.00 | 99.20 | 1339.20 | USD | ok | |
| harbor_receipt_HP-55120.pdf | HP-55120 | 2026-12-02 | Harbor Print & Paper | 48.50 | 9.70 | 58.20 | GBP | ok | |

The file is written as UTF-8 with a BOM so Excel opens it without garbling non-ASCII vendor names.

### `summary.json`

```json
{
  "documents_scanned": 3,
  "documents_extracted": 3,
  "documents_failed": 0,
  "totals_by_currency": {
    "USD": {"documents": 1, "subtotal": "1240.00", "tax": "99.20", "total": "1339.20"}
  },
  "missing_field_counts": {},
  "documents": [
    {
      "source_file": "northwind_invoice_NW-2026-0417.pdf",
      "invoice_number": "NW-2026-0417",
      "date": "2026-11-03",
      "vendor": "Northwind Trading Co.",
      "subtotal": "1240.00",
      "tax": "99.20",
      "total": "1339.20",
      "currency": "USD",
      "status": "ok",
      "notes": []
    }
  ]
}
```

Totals are grouped by currency. The tool does **not** add USD, EUR, and GBP together, because that number would be meaningless without an exchange-rate decision.

## How it works

1. `pypdf.PdfReader` opens each PDF and extracts its text layer.
2. Text is normalized (whitespace, non-breaking spaces, line breaks).
3. Label regexes find each field. A label must be followed by a plausible value; percentages such as `(8%)` are not treated as tax amounts.
4. Amounts are parsed with `Decimal`, never binary floating point.
5. Slash dates default to month-first and flip to day-first when the first component is greater than 12.
6. Missing totals are derived only when both subtotal and tax exist, and the derivation is recorded in `notes`.
7. Each record is tagged `ok`, `partial`, or `failed`; failures never abort the batch.

## Limitations

This is a fast first pass, not an accounting system.

- **Text-based PDFs only.** Scanned images and phone photos have no text layer. They are reported as failed; use OCR (for example Tesseract) before running this tool.
- **English invoice labels.** The built-in aliases cover common English layouts. Unusual labels may need a small code change, or the Pro edition's `rules.json`.
- **No line-item extraction.** Only invoice-level totals are captured.
- **Heuristic dates.** Ambiguous slash dates (`03/04/2026`) default to month-first. Verify them for non-US vendors.
- **No FX conversion.** Multi-currency totals are kept separate.
- **No duplicate detection in the free edition.** It is available in Pro.

Always spot-check a few rows before importing into accounting software. The `notes` column tells you where the extractor had to infer something.

## Privacy

`invoice_parser.py` makes **no network requests**. It reads only the PDF paths inside `INPUT`, writes only to `--out-dir`, and prints a short console summary. There are no analytics, API keys, or cloud uploads. Invoices often contain client names and addresses, so local-only processing is a feature.

## Free vs. Pro

| | Free | Pro |
|---|:---:|:---:|
| Batch PDF extraction to CSV + JSON | ✅ | ✅ |
| Seven standard fields | ✅ | ✅ |
| Demo PDF generator | ✅ | ✅ |
| Duplicate invoice-number detection | — | ✅ |
| Duplicate amount detection (tolerance + date window) | — | ✅ |
| Formatted Excel expense ledger | — | ✅ |
| Monthly + vendor summary sheets | — | ✅ |
| Editable `rules.json` label aliases | — | ✅ |
| Custom extracted fields (for example PO number) | — | ✅ |

### → [Get PDF Invoice Parser Pro — $12](https://github.com/lcwhgzsyzc-boop/pdf-invoice-parser-cli/releases)

One purchase, no subscription. Includes the Pro CLI, the MIT core, `rules.json`, a demo dataset that exercises duplicates, and a commercial-use license.

## Roadmap

- [ ] Optional OCR hand-off for scanned invoices
- [ ] Configurable date-order preference (`--date-order mdy|dmy`)
- [ ] Additional currency-code aliases
- [ ] CSV column mapping for a fixed chart-of-accounts import

Open an issue with a **redacted** sample layout if a common English invoice format is not recognized. Never post real invoices, addresses, or tax IDs.

## Contributing

1. Fork the repository.
2. Add a test PDF generated with fake vendor names and amounts.
3. Keep the core dependency list to `pypdf`.
4. Run `python invoice_parser.py --demo`.
5. Open a pull request describing the layout that failed.

## License

MIT © 2026 pdf-invoice-parser-cli contributors. See [LICENSE](LICENSE).

---

Built for freelancers, bookkeepers, and small teams who would rather reconcile invoices than retype them.
