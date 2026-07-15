"""
Phase 1 — synthetic data generator.

Writes three CSVs into data/:
  internal.csv      -> our ledger        (looks like a real feed, NO labels)
  external.csv      -> the bank statement (also NO labels)
  ground_truth.csv  -> the answer key    (txn_id -> expected_status), used only for scoring

We control the data, so we know the true status of every txn -> honest precision/recall later.
"""
import os
import random
import datetime as dt
import pandas as pd

BANKS = ["JP Morgan", "HSBC", "Citi", "Barclays", "Deutsche Bank"]
BASE_DATE = dt.date(2025, 1, 1)


def random_date():
    # spread value dates across ~2 weeks -> gives ageing/trend charts something to show later
    return (BASE_DATE + dt.timedelta(days=random.randint(0, 13))).isoformat()


def generate(n=10_000, seed=42):
    random.seed(seed)                       # same data every run -> reproducible + testable
    internal, external, ground_truth = [], [], []

    for i in range(n):
        tid = f"TX{i:06d}"
        amount = round(random.uniform(100, 50_000), 2)
        counterparty = random.choice(BANKS)
        direction = random.choice(["DEBIT", "CREDIT"])
        vdate = random_date()

        base = dict(txn_id=tid, amount=amount, currency="EUR",
                    value_date=vdate, counterparty=counterparty,
                    direction=direction)

        internal.append({**base, "source": "internal"})

        # roll a die: what does this txn's statement twin look like?
        r = random.random()
        if r < 0.93:                                       # clean match
            ext, label = dict(base), "match"
        elif r < 0.95:                                     # amount off (fee/FX), beyond tolerance
            delta = random.uniform(2, 50)                  # > amount_tolerance (1.0) => a real break
            ext, label = {**base, "amount": round(amount - delta, 2)}, "amount_break"
        elif r < 0.97:                                     # settlement lag, beyond tolerance
            later = dt.date.fromisoformat(vdate) + dt.timedelta(days=random.randint(3, 8))
            ext, label = {**base, "value_date": later.isoformat()}, "date_break"
        elif r < 0.985:                                    # name spelled differently -> fuzzy territory
            ext, label = {**base, "counterparty": counterparty + " Chase"}, "name_break"
        else:                                              # in our books, NOT on the statement
            ext, label = None, "missing_external"

        if ext is not None:
            external.append({**ext, "source": "external"})
        ground_truth.append(dict(txn_id=tid, expected_status=label))

    # a few statement-only rows: on the bank statement, NOT in our books
    for j in range(int(n * 0.01)):
        tid = f"EX{j:06d}"                                 # EX prefix -> can't collide with TX ids
        external.append(dict(txn_id=tid,
                             amount=round(random.uniform(100, 50_000), 2),
                             currency="EUR", value_date=random_date(),
                             counterparty=random.choice(BANKS),
                             direction=random.choice(["DEBIT", "CREDIT"]),
                             source="external"))
        ground_truth.append(dict(txn_id=tid, expected_status="missing_internal"))

    random.shuffle(external)  # a real statement isn't in ledger order -> matching must not rely on order

    return pd.DataFrame(internal), pd.DataFrame(external), pd.DataFrame(ground_truth)


if __name__ == "__main__":
    os.makedirs("data", exist_ok=True)

    internal_df, external_df, truth_df = generate()

    internal_df.to_csv("data/internal.csv", index=False)
    external_df.to_csv("data/external.csv", index=False)
    truth_df.to_csv("data/ground_truth.csv", index=False)

    counts = truth_df["expected_status"].value_counts()
    total = len(truth_df)
    breaks = total - int(counts.get("match", 0))
    print(counts.to_string())
    print(f"\nTotal txns: {total}  |  breaks: {breaks}  ({breaks / total:.1%})")