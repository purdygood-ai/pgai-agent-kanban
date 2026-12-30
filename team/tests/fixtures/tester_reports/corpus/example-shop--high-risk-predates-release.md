# Verification Report: rc/v9.7.1

## Summary

The release is clean; one high-risk defect predates it and ships as a known
issue.

## Recommendation

SHIP-WITH-CONCERNS

## Systemic Risk

High

## Findings

### Finding 1: the nightly stock sync can double-count returns

**Category:** pre-existing-bug
**Fix Effort:** small (1 CODER task)
**Systemic Risk:** high
**Regression:** no
**Integrity Damage:** no
**Filed As:** BUG-9110

## Lint Findings (non-blocking)

None.
