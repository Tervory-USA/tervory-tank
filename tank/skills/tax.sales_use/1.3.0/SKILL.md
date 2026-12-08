---
name: tax-sales-use
description: Estimate US sales tax on an order and check which states a seller must register in. Use when a client ships across state lines.
---
# Sales tax across state lines

Use this skill when a client sells to buyers in other US states and wants to know the tax on an order, or whether their sales into a state mean they must register there.

## Where it applies

Only on the Tactical Nation, Inc group's own sites (AmmoSync, Shot Bonus, Custom Nation, TNGO TV, and the group's own FFL dealers as they come online). On client sites Tervory stops at add to cart and the client's checkout, payment processor and delivery handle tax, so this skill is not installed there. International orders carry no US sales tax: the buyer pays import duties and VAT.

## What it does

- **estimate**: works out the sales tax for an order shipped to a US address. It uses Tervory's own rates. Each rate cites the official government file or page it came from and the date it was read. County, city and district rates are loaded every quarter from each state's own files: the 24 Streamlined Sales Tax states, Alabama (the flat Simplified Sellers Use Tax rate, for sellers enrolled in it), Alaska (member towns and boroughs of its remote seller commission), Arizona, California, Florida, Hawaii, Illinois, Louisiana, Missouri (use tax), New Mexico, New York, Pennsylvania, South Carolina, Texas and Virginia, plus Denver. Colorado, Idaho and Mississippi have the statewide rate only: Colorado's rate site refuses automated readers, Idaho's resort-city taxes are run by the cities, and Mississippi has no local use tax for remote sellers.
- **nexus**: compares the client's sales into each state with that state's registration threshold (its "economic nexus" rule). It shows `register` for states the client has passed but is not registered in, and `approaching` when they are at 80% or more of a threshold.

## Rules you must follow

1. Never add tax to an order total. `adds_to_order_total` is always false. If `store_handles_tax` is true, the client's store checkout (Shopify, WooCommerce, BigCommerce) already charges tax: report the estimate and any difference, nothing more.
2. Never file a return, register the client or pay anything. The client or their accountant confirms and files. Say so whenever you show a figure. Tank prepares a worksheet for each state's return (taxable sales, tax by state, county, city and district, amount due) for them to key into the state's own return.
3. Always show `issues` with the figure in plain words:
   - `local_rates_not_included`: only the statewide rate is in the estimate, so city, county or district tax may be extra. This shows in Colorado and Idaho, and for places a state's file can only place by street address (special districts, tribal areas, annexed areas). In Florida the county surtax is worked out on the first $5,000 of each single item only (send each line's `quantity`); the rest of the item pays the state rate alone.
   - `address_incomplete`: give the county and city for local rates.
   - `shipping_and_exemptions_not_assessed`: shipping, exempt products and resale certificates are not counted.
   - `state_rate_unverified`: there is no checked rate for that date, so do not quote a figure.
   - `store_not_charging_tax`: the store is not charging tax on a taxable sale. Tell the client to check their store's tax settings.
   - `no_statewide_sales_tax`: AK, DE, MT, NH and OR have no statewide sales tax. Alaska towns may still charge local tax.
   - `international_buyer_pays_import_duties_and_vat`: the order ships outside the US, so there is no US sales tax.
4. Show the source link for every rate and threshold you quote.
5. Do not name or recommend any tax software company.

## Input

`operation` is `estimate` or `nexus`.

**For `estimate`:**
- `ship_to` (`state` is required; `county` and `city` are needed for local rates)
- `sale_date`
- `lines` (`line_id`, `net_amount` in USD)
- `store_checkout_charges_tax`
- optional `tax_charged`, which is what the store actually charged

**For `nexus`:**
- `as_of`
- `sales_by_state`: `{ "TX": { "amount": "120000", "transactions": 340 } }`, counted over each state's own period, which is shown in the result
- `registered`: the states the client is already registered in

The skill reads rates and thresholds from Tank. Do not pass them in.
