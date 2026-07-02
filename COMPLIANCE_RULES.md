# Amazon Product Research Agent — Compliance Rules

**Version:** 1.0
**Owner:** Jay
**Purpose:** Hard constraints loaded by every agent run. Non-negotiable. If any rule blocks an action, the agent stops and logs the reason. No exceptions, no overrides without an explicit human change to this file.

---

## 1. Scope & Separation

1.1. This agent performs **research only**. It does not list, price, purchase, or manage inventory on Amazon.

1.2. The agent must never authenticate as, reference, or interact with the operator's Amazon Seller Central account.

1.3. The agent must never authenticate using Selling Partner API (SP-API) credentials tied to the operator's seller account.

1.4. All third-party API accounts (Keepa, PA-API/Associates, SerpApi, Rainforest, etc.) must be registered under an email address and payment method that has no link to the operator's seller account.

1.5. The agent runs in a research environment logically separated from any device, browser profile, or network session used to access Seller Central.

---

## 2. Data Source Whitelist

The agent may only obtain Amazon data via the following sources:

2.1. **Keepa API** — historical BSR, price, sales rank, category data.

2.2. **Amazon Product Advertising API (PA-API)** — under a separate Associates account.

2.3. **Licensed third-party APIs** with documented terms permitting commercial research use (SerpApi, Rainforest API, DataForSEO Amazon endpoints).

2.4. **Manually seeded ASINs** pasted by the operator from public browsing.

2.5. **Google Trends** via pytrends.

2.6. **Trademark databases** — USPTO, EUIPO, UKIPO official APIs.

**Prohibited sources:**

- Direct HTTP scraping of amazon.com, amazon.co.uk, or any Amazon domain.
- Headless browser automation against Amazon pages.
- Any data source that itself scrapes Amazon without a documented licensing arrangement.
- Datasets of unclear provenance.

---

## 3. Rate Limiting & Operational Hygiene

3.1. Every API client must implement exponential backoff on 429/5xx responses.

3.2. Every API client must respect documented rate limits with a 20% safety buffer.

3.3. All API requests must be logged with timestamp, endpoint, status, and tokens consumed.

3.4. Credentials live in `.env` files, never in source control. `.env` is in `.gitignore`.

3.5. No credential, ASIN list, or research output is shared with any external service beyond the whitelisted APIs.

---

## 4. Category & Restriction Filters

The agent must reject candidates that fall into these categories unless the operator has explicitly enabled them in `config/approved_categories.yaml`:

4.1. **Gated by default on Amazon:**
- Topicals, supplements, ingestibles
- Beauty (some sub-categories)
- Grocery & gourmet
- Health & personal care
- Automotive parts
- Hazmat / dangerous goods
- Watches, fine jewellery
- Collectible coins
- Major appliances

4.2. **High-risk regardless of gating:**
- Items containing lithium batteries
- Products with age restrictions
- CE/UKCA-marked electronics without clear compliance documentation
- Children's products subject to CPSIA / UK toy safety regs
- Cosmetics

4.3. **Categorically prohibited:**
- Anything where the top three competing listings are sold by Amazon itself (Amazon Basics, Solimo, etc.)
- Anything where the brand owner is the dominant seller (private label opportunity is closed)
- Counterfeit-prone categories (luxury bags, sunglasses, branded electronics accessories)

---

## 5. Intellectual Property Checks

5.1. Before classifying any candidate as **wholesale** or **private label**, the agent must run a trademark check against:
- USPTO TESS (US)
- EUIPO eSearch (EU)
- UKIPO trademark search (UK)

5.2. Any live trademark match on the product name, brand name, or distinctive descriptor triggers an automatic flag. The candidate is not rejected outright (wholesale may still be legitimate with authorisation), but it is marked `ip_review_required: true` and the operator must manually confirm authorisation before the candidate is shortlisted.

5.3. Design patent and utility patent checks are out of scope for the automated layer. The reporting agent must include a reminder to the operator to perform manual patent searches for private label candidates.

5.4. No agent action may suggest counterfeiting, trademark infringement, or unauthorised resale of a branded product.

---

## 6. Review & Listing Manipulation Signals

The agent must flag and deprioritise candidates exhibiting:

6.1. Review velocity spikes inconsistent with sales rank trajectory.

6.2. High ratios of unverified reviews.

6.3. Sudden review count jumps following long dormancy.

6.4. Niches where multiple top listings show coordinated review patterns.

The agent does not participate in, recommend, or analyse strategies involving review manipulation, incentivised reviews, or any grey-hat tactics.

---

## 7. Profitability Calculation Rules

7.1. Margin calculations must use the **most recent published Amazon FBA fee schedule** stored in `config/fba_fees.yaml`. This file is reviewed quarterly.

7.2. Every margin calculation must include:
- Product cost (COGS)
- Inbound shipping estimate
- FBA fulfilment fee
- Referral fee (category-specific)
- Storage fee (monthly, prorated)
- Returns buffer (default 5%, configurable per category)
- PPC buffer (default 15% of revenue, configurable)
- VAT/sales tax handling per marketplace

7.3. Candidates with calculated net margin below the operator's threshold (default 20%) are deprioritised but not deleted.

7.4. The agent never presents gross margin as net margin. Reporting must show the full fee breakdown.

---

## 8. Logging & Auditability

8.1. Every agent run produces a timestamped log containing:
- Rules file version loaded
- Data sources queried
- Candidates evaluated
- Filters applied and candidates rejected (with reason)
- Final shortlist with rationale

8.2. Logs are retained for 12 months in `logs/` and are sufficient to reconstruct any recommendation.

8.3. If the operator ever needs to defend account activity to Amazon, these logs demonstrate the research process was compliant and decoupled from the seller account.

---

## 9. Human-in-the-Loop Requirements

The agent **must not** act autonomously on:

9.1. Final go/no-go decisions on any product.

9.2. Supplier outreach or purchasing.

9.3. Listing creation, pricing, or inventory decisions.

9.4. Any communication with Amazon, suppliers, or competitors.

The agent's output is always a ranked shortlist with rationale. The operator decides what happens next.

---

## 10. Change Control

10.1. This file is version-controlled. Every change is committed with a message explaining the rationale.

10.2. Rule relaxations (e.g. enabling a gated category) require an explicit edit to this file or to a referenced config file. The agent does not accept runtime overrides via prompts.

10.3. If the agent encounters a situation not covered by these rules, it stops and surfaces the gap to the operator rather than improvising.

---

**End of rules. Agent must confirm load of this file at the start of every run and abort if the file is missing, modified mid-run, or fails integrity check.**
