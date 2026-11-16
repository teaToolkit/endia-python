"""Answers recorded from service 0.16.88, read as the SDK's records. Each record declares exactly the members the service sends, so
an answer is read in full and a member the service has retired is not demanded.

The files in ``answers`` are the service's answers as it wrote them, with only the host's name replaced. Service 0.16.88 predates
the configuration key ``stateRefreshMilliseconds``, so ``info_answer`` adds it at its default, as the service's own contract test
writes it, and ``SYSTEM_STATE`` is written from that contract and the specification, because no recorded answer exists yet.
"""

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from endia._wire import read, wire_name
from endia.stats import HostStats
from endia.system import HostConfigurationView, HyperVStatus, SystemInfo, SystemState, VersionInfo

ANSWERS = Path(__file__).parent / "answers"


def answer(name: str) -> dict[str, Any]:
	value: dict[str, Any] = json.loads((ANSWERS / name).read_text(encoding="utf-8"))
	return value


def info_answer() -> dict[str, Any]:
	info = answer("info-0.16.88.json")
	info["config"]["stateRefreshMilliseconds"] = 1000
	return info


SYSTEM_STATE: dict[str, Any] = {
	"version": 7,
	"taken": "2026-11-16T09:30:00.0000000Z",
	"readMilliseconds": 12,
	"refreshIntervalMilliseconds": 1000,
	"hyperV": {"ready": True, "reason": None, "internetSwitch": "Default Switch", "internetSwitchPresent": True},
	"machines": [],
	"fleets": [],
}


def members(record: type[Any]) -> set[str]:
	return {wire_name(field) for field in dataclasses.fields(record)}


# Examples of use


def test_info_answer_is_read_without_the_retired_hyper_v_access_members() -> None:
	info = read(info_answer(), SystemInfo)

	assert info.server_version == "0.16.88"
	assert info.config.state_refresh_milliseconds == 1000
	assert info.config.build_cache_keep_gib == 20
	assert info.config.purpose_history_max_entries == 500
	assert info.config.default_address_pools is None


@pytest.mark.parametrize(
	("record", "members_of_answer"),
	[
		(SystemInfo, info_answer),
		(HyperVStatus, lambda: info_answer()["hyperV"]),
		(HostConfigurationView, lambda: info_answer()["config"]),
		(SystemState, lambda: SYSTEM_STATE),
		(VersionInfo, lambda: answer("version-0.16.88.json")),
		(HostStats, lambda: answer("host-stats-0.16.88.json")),
	],
	ids=lambda value: getattr(value, "__name__", ""),
)
def test_record_declares_exactly_the_members_the_service_sends(record: type[Any], members_of_answer: Any) -> None:
	assert members(record) == set(members_of_answer())


def test_host_stats_answer_carries_the_disk_and_network_rates() -> None:
	stats = read(answer("host-stats-0.16.88.json"), HostStats)

	assert stats.disk_bytes_per_second == pytest.approx(91526818.69639885)
	assert stats.network_bytes_per_second == pytest.approx(56420.059582919566)
