// Prints a tally's headline.
import type { Tally } from "./tally.js";

export function printTotal(tally: Tally): void {
  const line = tally.headline();
  console.log(line);
}
