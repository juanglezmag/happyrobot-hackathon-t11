# Nimbus Telecom business rules (snapshot of the Twin, 2026-11-28)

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

## Discount policy
Maximum 15%, in steps of 5, 10 or 15%. Requires a reason and a 12-month commitment. The setup
fee can be waived.

## Objection playbook
- Too expensive / another company offers less: ask what they pay today and what they need, then
  quote the right plan. A discount is the last step, not the first.
- Happy with my provider: ask one question about speed or price, do not push.
- Call me later: offer to call back, do not insist.

## Do not
Do not quote prices from memory. Do not promise future discounts. Do not sell a bundle someone
does not need.
