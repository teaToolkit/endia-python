"""Progress: how far the work of a fleet or machine has got, as its caller reported it.

A caller reports counts in whatever it counts, such as files, tests or images, and a stage, the words for what the work is doing
now. EastIndia stores the counts, adds them up and never estimates. A machine reports its own counts. A fleet reports none of
its own: its done figure is the sum of its machines' progress, and its total is its own workload or the sum of its machines'
workloads. Counts are reported with ``FleetsClient.update`` and ``MachinesClient.update``, as ``endia update`` does.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


class WorkloadOn:
	"""Where a fleet's total comes from. A workload is held on the fleet or on its machines, never on both."""

	FLEET = "fleet"
	"""The fleet's own workload is the total."""

	MACHINES = "machines"
	"""The total is the sum of the workloads of its machines."""


@dataclass(frozen=True, kw_only=True, slots=True)
class MachineProgress:
	"""The progress a machine reported."""

	updated: datetime
	"""When the machine's values last changed."""

	stage: str | None = None
	"""What the work is doing now, in the caller's words. Only a machine outside a fleet has one: its fleet's stage covers the machines of a fleet."""

	progress: int | None = None
	"""The amount of work the machine has done, in the caller's unit."""

	workload: int | None = None
	"""The total amount of work, in the same unit. None when no total was reported."""


@dataclass(frozen=True, kw_only=True, slots=True)
class FleetProgress:
	"""The progress of a fleet, which the service works out each time it is read, counting only machines that are not at 0 of 0.

	When nothing is reported, ``done`` and ``total`` are None. Machines' progress alone gives ``done``, their sum, and no ``total``.
	A workload on the fleet gives ``total`` as that workload; workloads on machines give the sum of those workloads.
	"""

	open_ended: bool
	"""Whether a running machine has no workload, so that the total does not yet cover all the work. Only workloads on machines set it."""

	updated: datetime
	"""When the newest change was made to the values of the fleet or any of its machines."""

	stage: str | None = None
	"""What the work is doing now, in the caller's words."""

	done: int | None = None
	"""The sum of the machines' progress, or None when no machine reported progress."""

	total: int | None = None
	"""The amount of work to do: the fleet's workload or the sum of its machines', or None when neither was reported."""

	workload_on: str | None = None
	"""Where ``total`` comes from, one of ``WorkloadOn``, or None when no workload was reported."""


def check_count(name: str, value: int | None) -> None:
	"""Refuses a count that is not an integer of -1 or more, where -1 removes the value.

	Raises:
		ValueError: The count is a bool, not an integer, or below -1.
	"""
	if value is None:
		return
	if isinstance(value, bool) or not isinstance(value, int) or value < -1:
		raise ValueError(f"{name} is an integer of 0 or more, or -1 to remove it; found {value!r}.")
