"""Read deployment and active-registration generations from private state."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

from infrastructure.operator._interfaces import FilesystemAdapter


_CURRENT_REVISION = re.compile(
    r"^app-platform-edge-g(?P<generation>[1-9][0-9]*)-[0-9a-f]{12}$"
)


@dataclass(frozen=True, slots=True)
class GenerationStatusResult:
    """Two independently advanced local generation numbers and read blockers."""

    outcome: str
    current_progress_generation: int | None
    current_generation: int | None
    blockers: tuple[str, ...] = ()


def _generation(value: object) -> int:
    """Return one positive non-boolean generation or reject the stored value."""

    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("stored generation is invalid")
    return value


class LocalGenerationStatus:
    """Read generation numbers without credentials, provider access, or mutation.

    The deployment generation comes from the completed ``runtime-activation``
    output in ``current-progress.v1.json``. The active registration generation
    is parsed directly from the revision named by ``generations/current.v1.json``.
    Both pointer files are mandatory and their absence fails immediately before
    either number is reported. Once they exist, each content read fails
    independently so an operator can see one valid value while diagnosing a
    malformed record. A difference between valid values is informational
    because registration can advance after platform deployment.
    """

    def __init__(self, filesystem: FilesystemAdapter) -> None:
        self._filesystem = filesystem

    def _read_object(self, path: str) -> dict[str, Any]:
        payload = self._filesystem.read_state(path)
        if payload is None:
            raise ValueError("stored generation record is missing")
        try:
            value = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("stored generation record is invalid") from error
        if not isinstance(value, dict):
            raise ValueError("stored generation record is invalid")
        return value

    def _current_progress_generation(self, environment: str) -> int:
        progress = self._read_object(
            f"environments/{environment}/current-progress.v1.json"
        )
        completed = progress.get("completed")
        if progress.get("environment") != environment or not isinstance(
            completed,
            list,
        ):
            raise ValueError("stored deployment progress is invalid")
        runtime_stages = [
            stage
            for stage in completed
            if isinstance(stage, dict)
            and stage.get("stage_id") == "runtime-activation"
        ]
        if len(runtime_stages) != 1:
            raise ValueError("runtime activation progress is unavailable")
        outputs = runtime_stages[0].get("outputs")
        if not isinstance(outputs, list):
            raise ValueError("runtime activation output is invalid")
        bindings = [
            output.get("value")
            for output in outputs
            if isinstance(output, dict)
            and output.get("name") == "active-runtime-binding"
        ]
        if len(bindings) != 1 or not isinstance(bindings[0], str):
            raise ValueError("runtime activation output is unavailable")
        try:
            binding = json.loads(bindings[0])
        except json.JSONDecodeError as error:
            raise ValueError("runtime activation output is invalid") from error
        if not isinstance(binding, dict):
            raise ValueError("runtime activation output is invalid")
        return _generation(binding.get("generation"))

    def _current_generation(self, environment: str) -> int:
        pointer = self._read_object(
            f"environments/{environment}/generations/current.v1.json"
        )
        if set(pointer) != {"generation_digest", "revision_name"}:
            raise ValueError("current generation pointer is invalid")
        digest = pointer.get("generation_digest")
        revision = pointer.get("revision_name")
        if (
            not isinstance(digest, str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None
            or not isinstance(revision, str)
        ):
            raise ValueError("current generation pointer is invalid")
        if revision == "app-platform-edge-initial":
            return 1
        matched = _CURRENT_REVISION.fullmatch(revision)
        if matched is None:
            raise ValueError("current generation revision is invalid")
        return _generation(int(matched.group("generation")))

    def read(self, environment: str) -> GenerationStatusResult:
        """Return both local generation numbers and stable per-record blockers.

        This method reads only path-bounded private operator files. It performs
        no writes or external calls. Either missing required pointer file returns
        immediately with neither number. Malformed or duplicate content
        produces a blocker and a ``None`` value for that source; a normal
        numerical difference does not block the result.
        """

        required_records = (
            (
                f"environments/{environment}/current-progress.v1.json",
                "CURRENT_PROGRESS_GENERATION_RECORD_MISSING",
            ),
            (
                f"environments/{environment}/generations/current.v1.json",
                "CURRENT_GENERATION_POINTER_MISSING",
            ),
        )
        for path, blocker in required_records:
            if self._filesystem.read_state(path) is None:
                return GenerationStatusResult(
                    "blocked",
                    None,
                    None,
                    (blocker,),
                )

        blockers: list[str] = []
        try:
            progress_generation = self._current_progress_generation(environment)
        except ValueError:
            progress_generation = None
            blockers.append("CURRENT_PROGRESS_GENERATION_READBACK_FAILED")
        try:
            current_generation = self._current_generation(environment)
        except ValueError:
            current_generation = None
            blockers.append("CURRENT_GENERATION_READBACK_FAILED")
        return GenerationStatusResult(
            "read" if not blockers else "blocked",
            progress_generation,
            current_generation,
            tuple(blockers),
        )


__all__ = ("GenerationStatusResult", "LocalGenerationStatus")
