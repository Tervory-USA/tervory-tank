---
name: tax-sales-use
description: Estimate US sales tax on an order and check which states a seller must register in. Use when a client ships across state lines.
---
# Sales tax across state lines

Use this skill when a client sells to buyers in other US states and wants to know the tax on an order, or whether their sales into a state mean they must register there.

## What it does

- **estimate**: works out the sales tax for an order shipped to a US address. It uses Tervory's own rates. Each rate cites the state or city's official page and the date it was checked.
- **nexus**: compares the client's sales into each state with that state's registration threshold (its "economic nexus" rule). It shows `register` for states the client has passed but is not registered in, and `approaching` when they are at 80% or more of a threshold.

## Rules you must follow

1. Never add tax to an order total. `adds_to_order_total` is always false. If `store_handles_tax` is true, the client's store checkout (Shopify, WooCommerce, BigCommerce) already charges tax: report the estimate and any difference, nothing more.
2. Never file a return, register the client or pay anything. The client or their accountant confirms and files. Say so whenever you show a figure.
3. Always show `issues` with the figure in plain words:
   - `local_rates_not_included`: only the statewide rate is in the estimate, so city and county tax may be extra.
   - `address_incomplete`: give the county and city for local rates.
   - `shipping_and_exemptions_not_assessed`: shipping, exempt products and resale certificates are not counted.
   - `state_rate_unverified`: there is no checked rate for that date, so do not quote a figure.
   - `store_not_charging_tax`: the store is not charging tax on a taxable sale. Tell the client to check their store's tax settings.
   - `no_statewide_sales_tax`: AK, DE, MT, NH and OR have no statewide sales tax. Alaska towns may still charge local tax.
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
