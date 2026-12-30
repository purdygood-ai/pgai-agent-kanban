# Verification Report: rc/v9.7.0

## Summary

The tax table reload regressed. Findings use the older field set, with an
Integrity Damage line in place of Integrity.

## Recommendation

SHIP-WITH-SERIOUS-CONCERNS

## Systemic Risk

High

## Findings

### Finding 1: tax rates stay stale after a reload

**Category:** bug
**Severity:** high
**Fix Effort:** small (1-2 CODER tasks)
**Systemic Risk:** high
**Regression:** yes
**Integrity Damage:** yes
**Filed As:** BUG-9109

## Lint Findings (non-blocking)

None.
