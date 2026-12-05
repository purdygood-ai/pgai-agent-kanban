package tally

import "testing"

func TestRecordAddsTheScaledValue(t *testing.T) {
	tl := New()
	tl.Record(4)
	if got := tl.Describe(); got != "1 items, total 8" {
		t.Errorf("Describe() = %q, want %q", got, "1 items, total 8")
	}
}
