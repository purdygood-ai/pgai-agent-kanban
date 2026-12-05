//! A tally that records scaled values and describes itself.

use crate::util::{add, scale};

pub struct Tally {
    total: i64,
    count: i64,
}

impl Tally {
    pub fn new() -> Self {
        Tally { total: 0, count: 0 }
    }

    pub fn record(&mut self, value: i64) {
        self.total = add(self.total, scale(value, 2));
        self.count = add(self.count, 1);
    }
}

pub trait Describe {
    fn describe(&self) -> String;

    fn headline(&self) -> String {
        let text = self.describe();
        text.to_uppercase()
    }
}

impl Describe for Tally {
    fn describe(&self) -> String {
        format!("{} items, total {}", self.count, self.total)
    }
}
