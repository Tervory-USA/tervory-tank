# tax.sales_use

## 1.3.0 (2026-12-08)

- Florida's county surtax is now capped at the first $5,000 of each single item (s. 212.054(2)(b), F.S.), using the cap Tank's loader puts on Florida rules (`item_cap`). Lines take an optional `quantity` (default 1); each tax shows its `taxable` amount.
- New eval: two $7,000 items in Miami-Dade.

## 1.2.0 (2026-12-07)

- Local rates for 13 more states from their own files, loaded by Tank each quarter: AL (SSUT), AK, AZ, FL, HI, IL, LA, MO, NM, NY, PA, SC, VA. Colorado, Idaho and Mississippi stay statewide, with the reason in the skill text.
- A local rate that applies statewide (Alabama's flat SSUT rate) counts as local tax: no `local_rates_not_included` when it applies.
- New eval: Alabama SSUT.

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
