"""A destination adapter for the core's tests, named in an environments file as `toys.outbox:Outbox`: it writes each
output's file into the `folder` its definition gives, counting deliveries in `deliveries.txt`, and fails while its
definition says `fail = true`."""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

from trellis.destinations import Artifact


class Outbox:
    def __init__(self, folder: Path, *, fail: bool) -> None:
        self.folder, self.fail = folder, fail

    @classmethod
    @contextmanager
    def open(cls, config: Mapping[str, object]) -> Generator[Outbox]:
        yield cls(Path(str(config["folder"])), fail=bool(config.get("fail", False)))

    def deliver(self, artifact: Artifact) -> None:
        if self.fail:
            msg = "the outbox is down"
            raise ConnectionError(msg)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / artifact.file.name).write_bytes(artifact.content())
        with (self.folder / "deliveries.txt").open("a") as deliveries:
            deliveries.write(f"{artifact.name}\n")
