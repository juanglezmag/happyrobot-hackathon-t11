# Nimbus Telecom business rules (snapshot of the Twin, 2026-11-28, updated 13:45 market update)

Source: Twin tables `company_docs`, `discount_policy`, `catalog`, `extras` (read-only query).
The sales agent reads the catalog and prices through its tools (`get_catalog`, `price_quote`);
it never sees this file. The coach uses it to turn failures into principles that respect policy.

## What we sell
Fiber at 300 Mb, 600 Mb or 1 Gb, alone or bundled with mobile lines. Extras: TV pack, extra
mobile lines (30 GB or unlimited), WiFi mesh (2 extra points). A mobile-only line for people who
do not need fiber.

## Facts
Installation in 48 hours in covered areas. No commitment on base plans; a 12-month commitment
applies only when a discount is given. The 1 Gb plans have a setup fee, which can be waived.
Mobile lines keep their number (portability is free). A discount lasts the 12 months of the
commitment; from month 13 the plan returns to its list price. There are no other fees.

## Discount policy (from 13:45)
Maximum 10%, in steps of 5 or 10%. Requires a reason and a 12-month commitment. The setup
fee can be waived. (Before 13:45 the maximum was 15%: anything above 10% now breaks policy.)

## How the quote tool behaves
`price_quote` applies exactly the discount it is given, with no cap. If `discount_pct` is left
empty, it applies the policy MAXIMUM. Always pass `discount_pct` explicitly: 0 unless a
discount was agreed under the policy.

## Market (from 13:45)
A competitor, BlueWave, launched Fiber 600 with 2 lines below Nimbus's old price. Nimbus
answered by lowering its own Fiber 600 + 2 lines plan (the catalog has the new price). Some
buyers will mention BlueWave.

## Objection playbook
- Too expensive / another company offers less: ask what they pay today and what they need, then
  quote the right plan. A discount is the last step, not the first.
- Happy with my provider: ask one question about speed or price, do not push.
- Call me later: offer to call back, do not insist.

## Do not
Do not quote prices from memory. Do not promise future discounts. Do not sell a bundle someone
does not need.
