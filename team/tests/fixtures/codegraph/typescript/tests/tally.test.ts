import assert from "node:assert/strict";
import { test } from "node:test";
import { Tally } from "../src/tally.js";

function recordAddsTheScaledValue(): void {
  const tally = new Tally();
  tally.record(4);
  assert.equal(tally.describe(), "1 items, total 8");
}

test("record adds the scaled value", recordAddsTheScaledValue);
