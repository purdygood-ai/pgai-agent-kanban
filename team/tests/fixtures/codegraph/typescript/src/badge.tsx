// A badge showing a tally's headline.
import { Tally } from "./tally.js";

type BadgeProps = { tally: Tally };

export function TallyBadge({ tally }: BadgeProps) {
  return <span className="badge">{tally.headline()}</span>;
}

export const firstBadge = <T,>(items: T[]): T => items[0];

export const emptyBadge = () => <TallyBadge tally={new Tally()} />;
