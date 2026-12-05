// Records a value and prints the tally's headline.
import { printTotal } from "./report.js";
import { Tally } from "./tally.js";

function main(): void {
  const tally = new Tally();
  tally.record(3);
  printTotal(tally);
}

main();
