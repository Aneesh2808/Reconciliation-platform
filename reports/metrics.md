# Reconciliation metrics

_Generated 2026-08-02 07:56 — reproducible from `make run`._

## Headline KPIs
| metric | value |
| --- | --- |
| Total transactions | 19,944 |
| Match rate | 91.98% |
| Open breaks | 810 |
| Outstanding break value | EUR 5,389.21 |
| Alerts raised | 491 |

## Break detection (all break types pooled, vs ground truth)
| metric | value |
| --- | --- |
| Precision | 1.0 |
| Recall | 1.0 |
| F1 | 1.0 |
| Accuracy | 1.0 |
| True breaks | 810 |
| Flagged | 810 |
| TP / FP / FN | 810 / 0 / 0 |

Recall on the `missing_*` classes is the metric to watch: an unmatched payment is
unexplained cash.

### Per-class
| label | support | tp | fp | fn | precision | recall | f1 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| amount_break | 206 | 206 | 0 | 0 | 1.0 | 1.0 | 1.0 |
| date_break | 201 | 201 | 0 | 0 | 1.0 | 1.0 | 1.0 |
| match | 9290 | 9290 | 0 | 0 | 1.0 | 1.0 | 1.0 |
| missing_external | 156 | 156 | 0 | 0 | 1.0 | 1.0 | 1.0 |
| missing_internal | 100 | 100 | 0 | 0 | 1.0 | 1.0 | 1.0 |
| name_break | 147 | 147 | 0 | 0 | 1.0 | 1.0 | 1.0 |

### Confusion (truth x predicted)
| truth | amount_break | date_break | match | missing_external | missing_internal | name_break |
| --- | --- | --- | --- | --- | --- | --- |
| amount_break | 206 | 0 | 0 | 0 | 0 | 0 |
| date_break | 0 | 201 | 0 | 0 | 0 | 0 |
| match | 0 | 0 | 9290 | 0 | 0 | 0 |
| missing_external | 0 | 0 | 0 | 156 | 0 | 0 |
| missing_internal | 0 | 0 | 0 | 0 | 100 | 0 |
| name_break | 0 | 0 | 0 | 0 | 0 | 147 |

## AML rules — false-positive rate
| rule | severity | alerts | fp_rate |
| --- | --- | --- | --- |
| structuring | HIGH | 137 | 0.0137 |
| velocity | MEDIUM | 354 | 0.0354 |
| round_amount | LOW | 0 | 0.0 |

The Phase-1 generator injects reconciliation breaks but **no laundering**, so by
construction there are zero true positives and every alert above is a false
positive. This is the noise floor each rule produces at its configured threshold:
tightening a threshold lowers it but also lowers recall on any real pattern —
production tunes this against analyst feedback.

## Persistence
run_id `1` — {'runs': 1, 'transactions': 19944, 'breaks': 810, 'alerts': 491}
