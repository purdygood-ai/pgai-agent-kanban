# Verification Report: rc/v9.4.1

## Executive Summary

A one-line fix to the shipping-rate cache. Everything verifies.

## Recommendation

PASS

## Systemic Risk

Low

## Findings

The example below is the template's own shape and is not a finding:

```markdown
### Finding 9: a heading inside a fence
**Category:** bug
**Filed As:** BUG-9199
```

### Finding 1: the cache refreshes on a rate change

**Category:** pass-with-caveat
**Fix Effort:** small
**Systemic Risk:** low
**Caveat:** checked against the sandbox carrier only

### Finding 2: the slow carrier check

**Category:** pass (not triggered, run anyway)
**Regression:** no
**Integrity:** none

## Lint Findings (non-blocking)

None.
