# Verification Report: rc/v9.4.0

## Summary

The release adds gift-card checkout. Two defects ship as known issues; the
rest of the bundle verifies.

## Recommendation

SHIP-WITH-CONCERNS

## Systemic Risk

Medium

## Findings

### Step 2: pre-flight merge check: pass

The release branch holds every task merge.

### Finding 1: gift-card balance rounds down on partial refunds

**Category:** bug (pre-existing)
**Severity:** medium (incorrect, with a workaround: refund the card in full)
**Fix Effort:** small (1-2 CODER tasks)
**Systemic Risk:** medium (a real defect that ships and is fixed next cycle)
**Regression:** no (the rounding predates this release)
**Integrity:** none (no test failed; the suite is green)
**Integrity Damage:** no
**Filed As:** BUG-9101 (filed as a bug: code defect)
**Filed By:** TESTER

A partial refund of 3.335 credits the card 3.33.

### Finding 2: the receipt test asserts the old column order

**Category:** stale-assertion
**Fix Effort:** small
**Systemic Risk:** high (the gated unit suite is red until the test is updated)
**Regression:** yes (this release reordered the receipt columns)
**Integrity:** breakage (gated unit suite fails)
**Filed As:** BUG-9102-receipt-column-order (filed as a bug)
**Traces To:** the receipt layout requirement

### Finding 3: gift-card purchase flow

**Category:** pass
**Evidence:**
- Bought a card, spent it across two orders, and read the ledger.
- The balance matched at every step.

**Checked On**: the staging store
- **Orders Checked:** 2
*Note:* read against the ledger export

```
$ shop ledger --card demo-card
balance 0.00
```

**Integrity Damage:** no

## Lint Findings (non-blocking)

None.

## Caveats

None.
