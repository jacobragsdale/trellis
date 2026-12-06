"""Loading machinery: row schemas to typed DataFrames and PyArrow tables (`frames`), dataset and provider declarations
(`dataset`), shadow-diff reconciliation (`shadow`), the loading graph (`graph`), layers and patches (`layers`), and
datasets fetched through their sources (`loader`). `frames`, `dataset`, `graph` and `shadow` do no I/O, so model code
and workers may import them; `layers` and `loader` are for the parent alone."""
