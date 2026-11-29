"""The trellis contract, as tests: the default params validate, every portfolio of the fixture is accepted, and the
model's code cannot reach I/O. `trellis.testing.ContractTests` says more."""

from trellis.testing import ContractTests

from trellis.example import model


class TestContract(ContractTests):
    model = model
