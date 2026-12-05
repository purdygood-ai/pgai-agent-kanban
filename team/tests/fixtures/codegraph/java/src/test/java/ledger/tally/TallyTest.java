package ledger.tally;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class TallyTest {
    @Test
    void recordAddsTheScaledValue() {
        Tally tally = new Tally();
        tally.record(4);
        assertEquals("1 items, total 8", tally.describe());
    }
}
