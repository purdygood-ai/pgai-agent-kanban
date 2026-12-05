package ledger.util;

/** Arithmetic helpers. */
public final class MathX {
    /** Returns a plus b. */
    public static int add(int a, int b) {
        return a + b;
    }

    /** Returns value added to itself factor times. */
    public static int scale(int value, int factor) {
        int total = 0;
        for (int i = 0; i < factor; i++) {
            total = add(total, value);
        }
        return total;
    }
}
