// Package mathx holds arithmetic helpers.
package mathx

// Add returns a plus b.
func Add(a, b int) int {
	return a + b
}

// Scale returns value added to itself factor times.
func Scale(value, factor int) int {
	total := 0
	for i := 0; i < factor; i++ {
		total = Add(total, value)
	}
	return total
}
