// Command ledger records a value and prints the tally's headline.
package main

import (
	"example.com/ledger/report"
	"example.com/ledger/tally"
)

func main() {
	t := tally.New()
	t.Record(3)
	report.PrintTotal(t)
}
