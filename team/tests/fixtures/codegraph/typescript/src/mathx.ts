// Arithmetic helpers.

export function add(a: number, b: number): number {
  return a + b;
}

// Returns value added to itself factor times.
export const scale = (value: number, factor: number): number => {
  let total = 0;
  for (let i = 0; i < factor; i++) {
    total = add(total, value);
  }
  return total;
};
