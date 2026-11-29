"""Loading machinery: row schemas to typed DataFrames (`frames`), what declares a dataset (`dataset`), and datasets
fetched through their sources (`loader`). `frames` and `dataset` do no I/O, so prep and the solve may import them;
`loader` is for the parent alone. The datasets themselves are declared in `trellis.datasets`."""
