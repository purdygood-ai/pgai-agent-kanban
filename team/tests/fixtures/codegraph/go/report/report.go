// Package report prints a tally's headline.
package report

import (
	"fmt"
	"strings"

	"example.com/ledger/tally"
)

// PrintTotal prints the tally's description in upper case.
func PrintTotal(t *tally.Tally) {
	line := strings.ToUpper(t.Describe())
	fmt.Println(line)
}
