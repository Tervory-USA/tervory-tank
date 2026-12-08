# tax.sales_use

## 1.1.0 (2026-12-07)

- County and city rates from Tank's quarterly loader: the Streamlined Sales Tax states' rate files, the Texas Comptroller and California CDTFA, each version dated and cited.
- Ship-to counties and cities are compared the way the rate files name them: "Hill County" matches "Hill".
- The skill text names which states have local rates and points to Tank's return worksheet.

## 1.0.0 (2026-12-06)

- Estimate from Tank's cited statewide rates (45 states and DC), adding local rates where Tank has them for the address.
- Registration thresholds for every state with a sales tax, checked 6 Dec 2026.
- Report-only: never adds to an order, files or pays.
- International orders return no tax: the buyer pays import duties and VAT.
- Installed only on the group's own sites; client sites stop at add to cart.
