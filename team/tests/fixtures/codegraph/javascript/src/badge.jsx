// A badge showing a tally's headline.
import { Tally } from "./tally.js";

export function TallyBadge({ tally }) {
  return <span className="badge">{tally.headline()}</span>;
}

export const emptyBadge = () => <TallyBadge tally={new Tally()} />;
