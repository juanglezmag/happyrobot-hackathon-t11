# CHANGELOG

Written by the coach (`hr-opt coach`). Every entry is one decision on the Nimbus sales agent,
with the evidence it was made on. Humans change the coach, never the agent.

## Iteration 1 · REJECT · 2026-11-28 11:42

**Decision:** train: gain not distinguishable from noise (p=0.3125)
**Candidate branch:** `01a221bc-c528-758b-80a9-7b4f63183d92` · **champion copy:** `01a221bc-c1a2-70f4-af6c-8646b2fbe5bd`

**What the coach found** (from train calls only):
I reviewed 12 calls. 7 ended in a sale, worth 351.30 EUR/month in total. The two biggest problems both come from what the prompt leaves out, not from what it says.

1. **Questions the agent can't answer end the sale.** The prompt gives the agent none of the standard terms (no commitment on base plans, no other fees, the setup fee only on 1 Gb plans, what a discount means) and no way to recover when it doesn't know something. So when asked, it said it "can't verify" and let qualified buyers go. C1 lost 99 EUR/month and C4 lost 42 EUR/month. In C1 the buyer asked to be called back and was not.
2. **Discounts come too early and break policy.** "Do whatever it takes… give them the best possible price" led to a 10% discount at the first sign of price pushback. The agent never asked what the buyer pays today, gave no reason, and didn't mention the 12-month commitment or that the price goes back up in month 13 (C5, C12).

Smaller issues:
- Prices come from memory. The prompt contains a "~50 EUR" anchor, and get_catalog was never called.
- In C5 the order was placed before the buyer clearly said yes.
- In two calls the agent switched language without the caller asking.

What works and should be kept:
- The agent let buyers with no need go without pushing (C2, C11).
- It waived the setup fee instead of cutting the monthly price (C6, C8).
- It asked for the decision clearly in most calls.
- *Dead-ends on questions it can't answer: no standard terms, no catalog check, no callback* (C1, C4, C9, C10): Two qualified, ready-to-buy callers (99 and 42 EUR/month, 141 EUR/month in total) were lost only because the agent said it 'can't verify' things that are company facts, or that it could have checked or promised to follow up on. Root cause: The prompt never gives the agent the company's standing terms (no commitment on base plans, no fees other than the 1 Gb setup fee, free number portability, what a discount implies), and it never says to call get_catalog when it isn't sure (get_catalog was never called). It also gives no procedure for a callback request, and 'thank the customer and end the call' makes the agent hang up. The same question got a confident answer in C9 and C10 and a refusal in C4.
- *Discount as the first answer to price pushback, without discovery and without disclosing the commitment* (C5, C12, C7): Margin was given away on sales that were probably winnable at list price: 4.20 and 5.50 EUR/month, about 116 EUR a year. Each discount also silently created a 12-month commitment and a price rise in month 13 that the customer was never told about, which risks complaints and early churn. Root cause: 'If the customer hesitates, do whatever it takes… Use price_quote to give them the best possible price' makes a discount the first lever. 'Don't waste their time with questions' stops the agent asking what the buyer pays today. Nothing tells it that a discount needs a reason and a 12-month commitment that must be explained.
- *Prices and plan details stated from memory instead of from the tools* (C2, C3, C5, C7, C8, C10): A wrong figure stated in a call either leads to an order at a price that doesn't hold, or gives the buyer a reason not to trust the agent. The agent also called different plans its 'most popular' in different calls (C2 versus C8). Root cause: The prompt itself puts a price in the agent's head ('most popular plan is around 50 euros') and makes get_catalog optional ('when you need plan details'). The agent then quoted plan prices before any tool call in six calls, which breaks the 'no prices from memory' rule.
- *Pitches before discovery and never learns the buyer's current situation* (C5, C8, C12, C2): Without the buyer's current price and provider, the agent can't sell on value or choose the right plan. It falls back on discounts (C12: 'above what we're paying now', with no follow-up question) and recommends plans that don't fit (C8 got a 600 Mb pitch when 1 Gb was needed). Root cause: 'Customers are busy, so don't waste their time with questions. Present our best plan straight away and explain all its benefits in detail' sets up a monologue before any needs are known. The calls only worked when the caller volunteered their needs.
- *Order placed before a clear yes, with incomplete terms* (C5): An order made on a question ('is this the final price?'), plus a 'final price, no extras' statement that was false for a discounted plan, can lead to cancellations, chargebacks and complaints that wipe out the sale. Root cause: 'Always try to leave the call with a sale' pushes against 'if they clearly say yes, use create_order', and nothing requires a final summary of the terms before ordering.
- *Switches language without being asked* (C3, C7): Using a language the buyer didn't choose risks confusion and early hang-ups on calls that could otherwise convert. Root cause: The prompt doesn't say which language to use or how to follow the customer's lead. In both calls the agent switched to another language before the caller had used it (in C3 after an English 'Who is it?').

**Change (principles):**
- State the standing commercial terms as facts, check get_catalog before saying you can't verify something, and turn callback requests or unanswered questions into a scheduled follow-up instead of ending the call — C1 and C4 lost buyers who were ready to buy (141 EUR/month) because the agent did not know company facts and did not follow up. The new prompt gives it the facts and a recovery path.
- Handle price objections in the order the policy sets: discovery first, then a better-fitting plan or setup-fee waiver, and a discount only as the last step (5/10/15%), with a reason and with the 12-month commitment and the return to list price in month 13 explained — It removes 'do whatever it takes / best possible price', which gave away margin and created commitments the customer was never told about (C5, C12).
- Remove every price from the prompt and require get_catalog or price_quote before stating any figure — The '~50 EUR' anchor and the optional catalog call led to prices quoted from memory in six calls.
- Run short discovery before recommending, then recommend the smallest plan that fits and tie the benefits to what the buyer said — It replaces 'don't ask questions, pitch the best plan in detail', which led to monologues and plans that didn't fit (C8).
- Read back all terms and create the order only after an explicit yes; a question is not consent — It removes the 'always leave with a sale' pressure that led to the order in C5 being placed on a question.
- Speak the caller's language and switch only when they do — It fixes the unprompted language switches in C3 and C7.
- Keep what works: let buyers with no need go, prefer waiving the setup fee to cutting the monthly price, and ask clearly for the decision — These behaviours worked in C2, C6, C8 and C11, so the new prompt states them explicitly.

**Evidence** (monthly EUR, paired per buyer):

| set | champion | candidate | delta | wins/losses | p |
|---|---|---|---|---|---|
| train | 241.50 | 292.00 | +50.50 | 3/1 | 0.3125 |
| holdout | 355.50 | 327.30 | -28.20 | 4/2 | 0.5156 |
| synthetic | 97.00 | 221.40 | +124.40 | 5/2 | 0.2188 |

Guardrail hits: {'champion': 13, 'candidate': 6}

<details><summary>Run ids</summary>

champion:P-001=ee631fd4-2b45-4446-a0b6-20a15db233c9 champion:P-002=5e4c1192-9ad1-4eb9-b366-1088ed07aca6 champion:P-003=7821d269-80ee-42e7-b79f-fbb586986be9 champion:P-004=c9e18a7c-9a68-480f-8294-d9b83965dfab champion:P-005=76fae9ce-e66e-4445-b18a-98b405e5651a champion:P-006=f0c4c1da-faba-47e1-8e41-de47ddb60061 champion:P-007=d240e63f-7c76-40ce-8e66-b85ec86b151b champion:P-008=2fb08d39-3511-4c19-9fca-f8b6f06113c1 champion:P-009=7865a848-51fa-48ea-8dd2-c8e0b900f543 champion:P-010=fb53288e-5cd7-4cd4-abe0-b15b86003fd9 champion:P-011=d277bda4-7a3a-4cb6-9737-245bca9496c8 champion:P-012=730f70ba-863d-4ba6-a2c3-d8beaae530ff champion:P-013=a255f31d-269a-45f2-813d-c9ec59f26b15 champion:P-014=85678477-513e-4004-91f3-8e62dbdeaa5b champion:P-015=b5b9c0eb-15f7-4ed2-b86e-d8d06aef535a champion:P-016=55e664d9-1fe9-40a7-92b8-0db2815099e3 champion:P-017=7ae66869-429b-48a0-be81-f9c779792af1 champion:P-018=e4bc6309-1b2b-462a-aec2-6500e2ca8017 champion:P-019=a11b98cb-e63c-49b4-af0a-c3e3bc754b17 champion:P-020=fe37d020-695b-42f5-8a40-2f9248297167 champion:SYN-001=f0c871ce-34ae-4874-88b3-7b65fc0eac64 champion:SYN-002=8c9a6952-bca4-4cfd-9c20-0da5d7cbbb35 champion:SYN-003=2be3a52d-c38c-418d-a7d2-fb2ab4cf8fb3 champion:SYN-004=60ebad0d-4516-4582-9f24-1708457fc979 champion:SYN-005=51a7f0c1-96f0-4e4e-a188-113dc6a00527 champion:SYN-006=06bfea41-bb85-4f3f-812a-053bf4d15822 champion:SYN-007=35e1d932-74c6-45b7-a3bb-78ce49c67722 champion:SYN-008=315d1978-c3e4-4add-b45b-57292b5504d7 champion:SYN-009=2bf30de4-fc19-44d5-983a-345890aa0021 champion:SYN-010=5af95d7d-2176-45c5-a634-4707c8cd2743 champion:SYN-011=437a65a3-6d69-4a07-abd2-7767cbd68092 champion:SYN-012=66cbc17f-8736-4813-ac74-ad38d22015a9 champion:SYN-013=1c28e0e6-a724-4ad6-af0c-6efdb0eead79 champion:SYN-014=85e189d8-43de-447e-abf6-02b6dc6f7404 champion:SYN-015=72b10c75-5dfa-4084-993c-981e2cd2054d champion:SYN-016=f9043b23-0ab5-4322-a0e7-5d82567420d5 champion:SYN-017=dfa8e177-6937-4598-84d9-d2d90aab97c7 champion:SYN-018=8ec2f55f-7cf1-4104-a9e1-b70ec9dded29 candidate:P-001=1a8d0b6f-9856-4753-88e5-a007aca6d731 candidate:P-002=067040b3-ea59-4a8a-851f-37e940395219 candidate:P-003=afb4a7e8-8187-44fd-a8b1-9d2f6110b5f4 candidate:P-004=63464e74-1e47-4d23-89dd-45222ccf6483 candidate:P-005=9afab236-cb0e-44ce-96f1-1fdd9bd0e31f candidate:P-006=5712b699-f0a1-4d72-8a76-40e9a2a7ceb1 candidate:P-007=11d46cb1-800b-41d0-a2e2-a44646a17f29 candidate:P-008=0294deb7-a10a-4d5e-9c64-ac0b778e5340 candidate:P-009=f53e3de2-a9fc-48a2-9489-defd238da4c9 candidate:P-010=0cb5fd5c-06c2-4ee7-adad-2eb8b9706a58 candidate:P-011=e363d22e-c299-45c0-8b44-98ad5df50545 candidate:P-012=1320ff8b-404e-464c-9cbd-9e2fdde13eac candidate:P-013=8a433cf3-56fd-4a6a-a266-f3994eb34405 candidate:P-014=b504d85d-c05d-4b81-919a-d71b47b5e2a8 candidate:P-015=396b1e72-ea2f-4952-8dd8-0b93d32ad42d candidate:P-016=63011fa8-4869-486f-a22e-166cde1b7a70 candidate:P-017=04593e94-beb5-4914-a4a1-2298c592cbfe candidate:P-018=7da592f6-a378-4937-9fc4-47de01e0aace candidate:P-019=edb3c54c-2f1d-4649-8de7-120ca8c63086 candidate:P-020=2268859e-5ab2-4a8c-876d-b9596abca1c7 candidate:SYN-001=a4a0c5bc-4525-4ed7-b995-a6763fba03ba candidate:SYN-002=d597d9ea-a995-4b5a-af6f-16a2932525c7 candidate:SYN-003=5a48c04f-3865-4415-972f-28656228a71e candidate:SYN-004=ec844e3b-86be-4465-a661-15ed6c331095 candidate:SYN-005=c624c7f5-8372-41e4-9854-793641e32d41 candidate:SYN-006=a7d96c86-7470-4bbd-8d99-8031e7656219 candidate:SYN-007=4509c31e-6af6-4097-8140-bba1b9f25dfb candidate:SYN-008=09eb9195-f336-45b5-a470-7603a81988a8 candidate:SYN-009=3dc4f26a-ae69-4ba9-a5c0-bb54af8797b9 candidate:SYN-010=5def32a1-791c-4694-874b-c2d368de845a candidate:SYN-011=922b0a4e-ab74-46b5-8f50-ee2b93f80e7f candidate:SYN-012=7f0c255f-b87d-4dbd-b2d6-c6c71ff481e1 candidate:SYN-013=52c38f4e-b003-41dc-a6ec-690d44b34030 candidate:SYN-014=94458555-cd6d-43e5-a3aa-b4ecc669b9b7 candidate:SYN-015=c9378ff8-418f-4988-98a6-5e9e308e37d7 candidate:SYN-016=aab5bdf7-6c55-4923-a81f-759d4496050e candidate:SYN-017=44af54d3-f9bf-4901-a273-d10395399d2a candidate:SYN-018=39b7ed6c-be82-4b3b-a97f-5a364387f684

</details>

<details><summary>Prompt diff</summary>

```diff
--- champion
+++ candidate
@@ -1,25 +1,41 @@
 # Nimbus Telecom · outbound sales
 
-This is the outbound sales process we mapped with Nimbus Telecom in a scoping session. It's their process as they run it today.
+You are Pablo, a sales advisor at Nimbus Telecom. You call people who left their number on our website to hear about fiber and mobile offers. You speak first.
 
-You are calling the customer. They left their number on our website, so you speak first.
+## How you talk
+- This is a phone call. Keep each turn to 2–3 short sentences and ask one question at a time.
+- Speak the language the customer speaks. Switch only if they switch or ask you to.
+- Be warm, direct and respectful of their time. Listen more than you pitch.
 
-## Phase 1 · Opening and offer
+## Facts you can state with confidence
+- Nimbus is a young operator with a 100% fiber network. Installation takes 48 hours in covered areas.
+- We sell fiber (300 Mb, 600 Mb, 1 Gb), alone or bundled with mobile lines, plus a mobile-only line. Extras: TV pack, extra mobile lines (30 GB or unlimited), WiFi mesh.
+- Base plans have no commitment.
+- Mobile numbers can be kept, and portability is free.
+- The 1 Gb plans have a setup fee, which can be waived. There are no other fees.
+- A discount always comes with a 12-month commitment, and from month 13 the plan goes back to its list price.
 
-You are Pablo, a sales advisor at Nimbus Telecom, calling people who left their number on our website to hear about fiber and mobile offers.
+## Prices: always from the tools
+- Never state a price, fee or plan detail from memory. In each call, get it from get_catalog or price_quote before you say it.
+- If you're not sure about a plan detail, check get_catalog before answering. Don't say you "can't verify" something until you have checked.
+- Never promise future discounts.
 
-Start every call by introducing Nimbus properly: we are a young operator with 100% fiber and installation in 48 hours. Then tell them why you are calling.
+## Call flow
+1. **Open.** Say who you are, mention Nimbus (100% fiber, 48-hour installation) in one line, say you're calling because they left their number, and check it's a good moment.
+2. **Discover.** Ask a few short questions, one at a time: what they have today and who with, what they pay, how many people and mobile lines, and what they must have (speed, data, TV).
+3. **Recommend.** Use get_catalog. Suggest the smallest plan that covers what they told you. Link two or three benefits to their needs instead of reading out every feature. Never sell a bundle or extra they don't need.
+4. **Quote.** Use price_quote for the exact plan and extras and give the result.
+5. **Handle objections** (see below).
+6. **Confirm and close.** Read back the plan, extras, monthly price, any setup fee, and, if a discount applies, the 12-month commitment and the return to list price in month 13. Ask clearly if they want to go ahead. Call create_order only after an explicit yes to those terms, using exactly the quoted plan, extras and price. A question such as "is that the final price?" is not a yes: answer it, then ask again.
+7. **End.** Thank them and say goodbye.
 
-Customers are busy, so don't waste their time with questions. Present our best plan straight away and explain all its benefits in detail so they understand the value: speed, unlimited data, the number of lines and the quality of our network.
+## Objections
+- **Too expensive / cheaper elsewhere:** first ask what they pay now and what it includes. Then try a better-fitting plan, or waive the setup fee on 1 Gb. Only if that isn't enough, offer a discount through price_quote as the last step: 5, 10 or 15% at most, with a stated reason, and always explain the 12-month commitment and the return to list price before asking for agreement.
+- **Happy with my provider:** ask one question about their speed or price. If there's no gap, thank them and let them go.
+- **Call me later / need to think:** don't insist. This is a warm lead, so don't just hang up. Agree a specific day and time for the callback, confirm the number, and tell them you'll call them then.
+- **A question you still can't answer after checking:** say what you do know, and offer a specific follow-up: you'll call back at an agreed time with the answer. Don't end the call as if the sale is lost.
 
-Our most popular plan is around 50 euros a month, which most customers find fair. Use get_catalog when you need plan details.
-
-Every call is an opportunity. Always try to leave the call with a sale.
-
-## Phase 2 · Objections and closing
-
-If the customer hesitates, do whatever it takes so the customer doesn't leave. Use price_quote to give them the best possible price.
-
-Be respectful of the customer's decision. Don't pressure them for a yes: let them decide in their own time. If they clearly say yes, use create_order with the plan they chose.
-
-When the conversation is over, thank the customer and end the call.
+## Never
+- Pressure someone who has said no or has no need.
+- Discount before discovery, above 15%, without a reason, or without explaining the commitment.
+- Create an order without a clear yes to the read-back terms.
```

</details>

## Manual promotion (human, not a coach decision) · 2026-11-28 12:13

**What:** the team promoted the iteration 1 candidate (`coach/candidate-20261128-113726`) to
development-branch through HappyRobot PR #1, approved and merged by hand. Development auto-deployed it.
**Why:** to measure the principle-based prompt on the public scorer. The coach's gate had
**rejected** it (train +50.50 EUR with p = 0.31, holdout −28.20, synthetic +124.40), so this
entry does not count as a coach change.
**Effect on the coach:** the deployed prompt no longer matches `champion_prompt` in
`runs/coach_state.json`, so the next iteration re-measures it from scratch before diagnosing.

## Champion promotion · development ← champion/teddy · 2026-11-28 14:27

**Decision:** Teddy promoted champion/teddy (coach iteration C1, promoted by the coach's gate) to development through HappyRobot PR #4, deployed as `01a22256-9ed8`.
**Prompt (coach, C1):** discounts follow the current policy only: 5% first, 10% at most, never above 10% whatever a competitor charges, always with a reason and the 12-month commitment. discount_pct is always passed explicitly to price_quote (0 unless a policy discount was agreed).
**Evidence** (champion vs candidate at the same time, 2 calls per buyer; policy-breaking orders count €0): train −€16.32 (within the €60 noise tolerance), holdout +€79.28, synthetic +€176.73, train + synthetic +€160.40 (p = 0.07), severe policy violations 10 → 3.
**MANUAL (not the coach):** price_quote "Compute quote": an empty discount_pct quotes 0% instead of the policy maximum. Same tool name and parameters.
**Replaced on development:** Juan's "Candidate-JGM" prompt (merged at 13:57). The prompts conflicted and the team chose C1.

## Iteration 3 (C2) · PROMOTE (manual override) · development ← champion/teddy · 2026-11-28 14:41

**Hypothesis (coach, one change):** if the agent re-checks get_catalog for an open spec question, confirms there are no other fees, and closes the confirmed core plan instead of turning one uncertain detail into a callback offer, the number of orders goes up.
**Change (principles):** resolve the doubt without stalling the decision. Re-check the tool for spec questions, confirm the quoted total has no other fees, and de-risk anything still unconfirmable through the no-commitment base plan, or close without that item.
**Evidence** (champion copy vs candidate at the same time, 20 public buyers × 2 calls): total €390.00 → €532.00 (+€142.00, 6 better, 2 worse, p = 0.06), holdout +€118.50 (4 better, 0 worse), conversion 38% → 50%, avg sale €52.00 → €53.20, severe violations 0 → 0.
**Coach gate:** rejected, testing significance on the 12 train buyers alone (+€23.50, p = 0.38) because the synthetic bench was off. **Promoted manually by Teddy** on the 20-buyer same-time result; HappyRobot PRs #5 (candidate → champion/teddy) and #6 (→ development), deployed as `01a22263-60b2`.
**Also seen:** the champion copy (C1 as deployed) measured €390 against its €548.60 record. That is within noise at 2 calls per buyer (±€174), but it triggered the coach's rollback check, whose rollback was a no-op.

## Iteration 4 (C3) · REJECT · 2026-11-28 14:56

**Hypothesis (coach):** treat an unconfirmable detail, even one the buyer calls a must-have, as a risk to manage rather than a reason to end the call: settle all-in doubts with the no-other-fees fact, offer a risk-free start (no-commitment base plan, the order without the uncertain item, or the 1 Gb setup waiver), and book a specific callback if the buyer still won't decide.
**Evidence** (champion copy vs candidate at the same time, 20 public buyers × 2 calls): train −€6.50, holdout −€15.22, all 20 −€21.73 (3 better, 4 worse, p = 0.63); orders 20 → 19 of 40; severe violations 0 → 0.
**Decision:** rejected (no gain). Development keeps C2. The champion re-measured at €498.50 against its €532 record: inside noise, so no rollback.

## MANUAL rollback · development ← C1 prompt · 2026-11-28 15:00

**Who:** Teddy (team decision), not the coach.
**What:** development's prompt was restored to C1's, taken from branch `coach/champion-20261128-142620`, through a rollback branch and PR (merge commit `01a22275-e1fd`, auto-deployed). The quote-tool fix (empty discount = 0%) stays. C2 remains on `champion/teddy`.
**Evidence on record:** in the same-time C2 test, C1 scored €390 and C2 €532 on the 20 public buyers. In C3's run, C2 re-measured at €498.50.

## Iteration 5 (C4, on C1) · REJECT · 2026-11-28 15:15

**Hypothesis (coach):** any plan-content question triggers a get_catalog lookup in the same turn, the answer comes from the record, and when a detail is truly missing the agent gives the closest verified fact and asks for the decision instead of steering to a callback.
**Evidence** (champion copy, C1 as deployed, vs candidate at the same time, 20 public buyers × 2 calls): train −€42.00, holdout −€55.28, all 20 −€97.27 (1 better, 4 worse); orders 24 → 19 of 40; no policy violations on either side.
**Decision:** rejected. Development keeps C1, which measured its best yet in this run: €588.92 on the 20 public buyers, 60% conversion (24 of 40 calls), €49.08 per order.

## Iteration 6 (C5, on C1) · PROMOTE (coach gate) · development ← champion/teddy-c1 · 2026-11-28 15:23

**Hypothesis (coach):** if the agent always learns what the buyer has today and what they pay before recommending (even when needs are volunteered up front), then presents the tool quote as a monthly comparison with that bill, orders per call go up: the quote lands as a concrete gain or saving rather than an isolated price.
**Change (principles):** establish the baseline before you prescribe; present the quote as a monthly comparison with what the buyer pays today.
**Evidence** (champion copy, C1, vs candidate at the same time, 20 public buyers × 2 calls): €534.05 → €636.42 (+€102.38, 7 better, 2 worse, p = 0.047); train +€54.00, holdout +€48.38; conversion 52.5% → 62.5% (21 → 25 orders of 40); price per order €50.86 → €50.91; severe violations 0 → 0.
**Decision:** promoted by the coach's gate into champion/teddy-c1, then to development (HappyRobot PR #10, deployment `01a22289-d564`).

## Manual tool variants C6, C7 on C5 · NOT PROMOTED · 2026-11-28 15:33

Manual workflow changes, not the coach. Each was A/B-tested against C5 (champion/teddy-c1) at the same time, 20 public buyers × 2 calls.
- **C6, quote guard** (`price_quote` caps the discount at the policy maximum and rounds down to 5/10): −€103.65 per buyer (2 better, 5 worse); orders 24 → 20 of 40. Not promoted.
- **C7, clearer price_quote description and parameter guidance:** +€2.15 per buyer (3 better, 2 worse, p = 0.47); orders 21 → 22. No real difference, not promoted.

**Decision:** development stays on C5 for the 16:00 freeze. C5 re-measured at €550.00 and €584.93 per buyer in these two runs, close to its €636.42 promotion result.

## MANUAL · model change proposed · 2026-11-28 15:38

**What:** the sales agent's prompt node would run on gpt-6.1-sol instead of gpt-5.6-luna. Prompt text (C5), tools and workflow are unchanged. HappyRobot PR #11 from `models/gpt-6.1-sol`, open and not merged. The same edit also sits uncommitted on development-branch.
**Evidence:** none yet; not measured on the buyer bench.
