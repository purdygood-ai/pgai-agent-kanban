// Arithmetic helpers.

export function add(a, b) {
  return a + b;
}

// Returns value added to itself factor times.
export const scale = (value, factor) => {
  let total = 0;
  for (let i = 0; i < factor; i++) {
    total = add(total, value);
  }
  return total;
};
