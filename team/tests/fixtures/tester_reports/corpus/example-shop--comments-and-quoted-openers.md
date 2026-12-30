# Verification Report: rc/v9.6.1

<!-- Replace this comment with the report; keep the section order. -->

## Summary

The product page now escapes `<!--` in review text, so a review can no
longer hide the reviews below it.

## Recommendation

SHIP-WITH-CONCERNS

## Systemic Risk

Medium

## Findings

### Finding 1: a review quoting `<!--` still hides the star rating

**Category:** gap
**Fix Effort:** small (1 CODER task)
**Systemic Risk:** high
**Regression:** no
**Integrity:** breakage
**Filed As:** BUG-9108 (filed as a bug)
**Filed By:** TESTER
**Expected:** the rating shows beside every review
**Actual:** the rating is missing after a quoted opener

## Lint Findings (non-blocking)

None.
