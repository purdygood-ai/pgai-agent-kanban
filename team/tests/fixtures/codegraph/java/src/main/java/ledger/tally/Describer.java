package ledger.tally;

import java.util.Locale;

/** Anything that can describe itself, and say it loudly. */
public interface Describer {
    String describe();

    default String headline() {
        return describe().toUpperCase(Locale.ROOT);
    }
}
