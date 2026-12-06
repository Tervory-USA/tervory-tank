---
name: regulated-brands
description: Turn on a brand's dealer (FFL), age and state checkout steps in Zin.Zan. Use only when the brand itself sells items that need them.
---
# Regulated brands

Zin.Zan has no product limits. Any product can be in a video, a Live show, a Flare deal and a cart, and it checks out like any other. This skill is for a brand that wants its own checkout steps for the items it marks in its catalogue.

## What it turns on

- **Dealer (FFL) step:** for items the brand marks `requires_ffl`, the buyer gives a home address, picks a dealer in their home state (or enters their own licence), and the item is stopped if it is banned in that state.
- **Age and state rules:** for items with a minimum age, the buyer confirms their age once per cart. The brand's minimum is 18 or 21; the higher of the brand's and the item's applies. Items marked with a regulated class or state restrictions are held until Zin.Zan can hold the order with the store.

The steps run in code at checkout, only for a brand with this skill on. Nothing is checked while watching.

## How to use it

1. Run the skill with `enabled` and, when turning it on, `minimum_age` (18 or 21).
2. Send the returned `zinzan.body` to the returned `zinzan.route` on the brand's Zin.Zan host, signed as the brand's admin.
3. To turn it off, run it with `enabled: false` and send the result the same way.

## Rules you must follow

1. Only turn this on when the brand asks for it. Never turn it on because of what a product looks like.
2. Never mark products for the brand; the brand's catalogue says which items need a step.
3. Show `issues` in plain words when there are any.
