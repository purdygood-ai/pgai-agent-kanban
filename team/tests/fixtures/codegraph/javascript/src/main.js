// Records a value and prints the tally's headline.
import { Tally } from "./tally.js";
import { printTotal } from "./report.cjs";

function main() {
  const tally = new Tally();
  tally.record(3);
  printTotal(tally);
}

main();
