"""The body of an update: what ``FleetsClient.update`` and ``MachinesClient.update`` send, as ``endia update`` sends it."""

from __future__ import annotations

from typing import Any

from .progress import check_count
from .purposes import purpose_body


def update_body(
	*,
	purpose: str | None,
	purpose_detail: str | None,
	stage: str | None,
	workload: int | None,
	progress: int | None,
) -> dict[str, Any]:
	"""Gives the JSON of an update. A value left out as None is not sent, so the service leaves it as it is.

	A purpose of ``""`` is sent as ``null``, which clears the purpose. A stage of ``""`` ends the stage. A count of -1 removes
	that count.

	Raises:
		ValueError: Nothing is to change; ``purpose_detail`` is given without a non-empty ``purpose``; the purpose's title has a
			line break or its detail takes more than 65536 bytes in UTF-8; or a count is not an integer of -1 or more.
	"""
	if purpose_detail is not None and not purpose:
		raise ValueError("purpose_detail needs a purpose that is not empty.")
	check_count("workload", workload)
	check_count("progress", progress)
	body: dict[str, Any] = {}
	if purpose is not None:
		body["purpose"] = purpose_body(purpose, purpose_detail) if purpose else None
	if stage is not None:
		body["stage"] = stage
	if workload is not None:
		body["workload"] = workload
	if progress is not None:
		body["progress"] = progress
	if not body:
		raise ValueError("An update changes something: give purpose, stage, workload or progress.")
	return body
