# Verification Report: rc/v9.5.0

## Summary

The order export rewrite deletes saved carts on upgrade. Do not ship as is.

## Recommendation

SHIP-WITH-SERIOUS-CONCERNS

## Systemic Risk

High

## Findings

### Finding 1: upgrading drops every saved cart

**Category:** bug
**Severity:** high
**Fix Effort:** large (the migration must be rewritten)
**Systemic Risk:** high (shipping this release loses customer data)
**Regression:** yes
**Integrity:** destructive
**Filed As:** BUG-9103 (filed as a bug)

Regression: on the last release the same upgrade keeps every cart.

### Finding 2: the export skips orders with no shipping address

- **Category:** gap
**Fix Effort:** small-to-medium (2-3 CODER tasks)
**Systemic Risk:** medium
**Regression:** no
**Integrity:** breakage
**Filed As:** BUG-9104

Severity: low (not exercised, nothing failing). Digital orders carry no
address and fall out of the export.

### Finding 3: the coupon test fails on the base branch too

**Category:** pre-existing-bug
**Severity:** low
**Fix Effort:** small
**Systemic Risk:** low
**Regression:** no
**Integrity:** none
**Filed As:** BUG-9106

## Lint Findings (non-blocking)

None.
