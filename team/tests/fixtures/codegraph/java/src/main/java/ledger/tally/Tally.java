package ledger.tally;

import static ledger.util.MathX.add;
import static ledger.util.MathX.scale;

/** Keeps a running total and a count of recorded values. */
public class Tally implements Describer {
    private int total;
    private int count;

    public Tally() {
        this.total = 0;
        this.count = 0;
    }

    /** Adds value, scaled by two, to the total. */
    public void record(int value) {
        total = add(total, scale(value, 2));
        count = add(count, 1);
    }

    @Override
    public String describe() {
        return String.format("%d items, total %d", count, total);
    }
}
