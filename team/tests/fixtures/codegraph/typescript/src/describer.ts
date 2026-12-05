// Anything that can describe itself, and say it loudly.

export interface Describer {
  describe(): string;
}

export abstract class Shouter implements Describer {
  abstract describe(): string;

  headline(): string {
    return this.describe().toUpperCase();
  }
}
