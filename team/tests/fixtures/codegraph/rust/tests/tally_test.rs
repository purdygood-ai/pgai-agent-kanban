use ledger::tally::{Describe, Tally};
use ledger::util::add;

#[test]
fn record_adds_the_scaled_value() {
    let mut tally = Tally::new();
    tally.record(4);
    let text = tally.describe();
    assert_eq!(text, "1 items, total 8");
}

#[test]
fn add_sums_two_numbers() {
    let sum = add(2, 3);
    assert_eq!(sum, 5);
}
