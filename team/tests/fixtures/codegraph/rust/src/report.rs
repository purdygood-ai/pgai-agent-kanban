//! Prints a tally's headline.

use crate::tally::{Describe, Tally};

pub fn print_total(tally: &Tally) {
    let line = tally.headline();
    println!("{}", line);
}
