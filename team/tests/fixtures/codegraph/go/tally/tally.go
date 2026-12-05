// Package tally records scaled values and describes them.
package tally

import (
	"fmt"

	"example.com/ledger/mathx"
)

// Describer is anything that can describe itself.
type Describer interface {
	Describe() string
}

// Tally keeps a running total and a count of recorded values.
type Tally struct {
	total int
	count int
}

// New returns an empty tally.
func New() *Tally {
	return &Tally{}
}

// Record adds value, scaled by two, to the total.
func (t *Tally) Record(value int) {
	t.total = mathx.Add(t.total, mathx.Scale(value, 2))
	t.count = mathx.Add(t.count, 1)
}

// Describe says how many values were recorded and their total.
func (t Tally) Describe() string {
	return fmt.Sprintf("%d items, total %d", t.count, t.total)
}
