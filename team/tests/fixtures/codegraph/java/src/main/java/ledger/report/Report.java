package ledger.report;

import ledger.tally.Tally;

/** Prints a tally's headline. */
public final class Report {
    public static void printTotal(Tally tally) {
        String line = tally.headline();
        System.out.println(line);
    }
}
