use ledger::report::print_total;
use ledger::tally::Tally;

fn main() {
    let mut tally = Tally::new();
    tally.record(3);
    print_total(&tally);
}
