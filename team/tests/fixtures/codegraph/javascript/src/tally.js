// A tally that records scaled values and describes itself.
import { add, scale } from "./mathx.mjs";

export class Tally {
  constructor() {
    this.total = 0;
    this.count = 0;
  }

  record(value) {
    this.total = add(this.total, scale(value, 2));
    this.count = add(this.count, 1);
  }

  describe() {
    return `${this.count} items, total ${this.total}`;
  }

  headline() {
    return this.describe().toUpperCase();
  }
}
