// A tally that records scaled values and describes itself.
import { Shouter } from "./describer.js";
import { add, scale } from "./mathx.js";

export class Tally extends Shouter {
  private total = 0;
  private count = 0;

  record(value: number): void {
    this.total = add(this.total, scale(value, 2));
    this.count = add(this.count, 1);
  }

  describe(): string {
    return `${this.count} items, total ${this.total}`;
  }
}
