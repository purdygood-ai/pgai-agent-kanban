//! Arithmetic helpers.

pub fn add(a: i64, b: i64) -> i64 {
    a + b
}

pub fn scale(value: i64, factor: i64) -> i64 {
    let mut total = 0;
    for _ in 0..factor {
        total = add(total, value);
    }
    total
}
