package ledger;

import ledger.report.Report;
import ledger.tally.Tally;

/** Records a value and prints the tally's headline. */
public class Main {
    public static void main(String[] args) {
        Tally tally = new Tally();
        tally.record(3);
        Report.printTotal(tally);
    }
}
