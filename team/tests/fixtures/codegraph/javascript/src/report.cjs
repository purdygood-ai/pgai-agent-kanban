// Prints a tally's headline.
const { format } = require("node:util");

function printTotal(tally) {
  const line = format("%s", tally.headline());
  console.log(line);
}

module.exports = { printTotal };
