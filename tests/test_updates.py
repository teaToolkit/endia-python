"""Updates and progress through the fake service: the request each option sends, the client-side refusals, and the records read."""

import json
from typing import Any

import pytest
from aiohttp import web
from fake_service import FakeService

from endia import EastIndiaApiError, EastIndiaClient, ErrorCode
from endia.progress import WorkloadOn
from endia.purposes import PurposeAction

FLEET_SUMMARY: dict[str, Any] = {"name": "nightly", "status": "running(2)", "configFiles": [], "progress": None}
MACHINE_SUMMARY: dict[str, Any] = {
	"id": "0" * 32,
	"name": "lab-1",
	"fleet": "",
	"service": "lab",
	"index": 1,
	"image": "eastindia/development:latest",
	"imageDigest": "sha256:" + "c" * 64,
	"command": "",
	"created": "2026-11-04T09:00:00.0000000Z",
	"state": "running",
	"status": "Up 1 minute",
	"ready": True,
	"health": "none",
	"ports": [],
	"progress": None,
}
UPDATED = "2026-11-14T09:30:00.1234567Z"


def answering(body: Any, status: int = 200) -> Any:
	async def handler(_: web.Request) -> web.Response:
		return web.json_response(body, status=status)

	return handler


def sent_to_fleet(service: FakeService) -> dict[str, Any]:
	(request,) = service.requests_to("POST", "/v1/fleets/nightly/update")
	body: dict[str, Any] = json.loads(request.body)
	return body


def sent_to_machine(service: FakeService) -> dict[str, Any]:
	(request,) = service.requests_to("POST", "/v1/machines/lab-1/update")
	body: dict[str, Any] = json.loads(request.body)
	return body


# What an update sends


def test_a_fleet_update_posts_the_purpose_with_its_detail_and_reads_the_fleet_summary(
	service: FakeService, client: EastIndiaClient
) -> None:
	service.route("POST", "/v1/fleets/nightly/update", answering({**FLEET_SUMMARY, "progress": None}))

	fleet = client.fleets.update("nightly", purpose="Nightly UI run", purpose_detail="# Notes")

	assert sent_to_fleet(service) == {"purpose": {"title": "Nightly UI run", "detail": "# Notes"}}
	assert fleet.name == "nightly"
	assert fleet.status == "running(2)"


def test_a_purpose_without_a_detail_sends_the_title_alone(service: FakeService, client: EastIndiaClient) -> None:
	service.route("POST", "/v1/machines/lab-1/update", answering(MACHINE_SUMMARY))

	machine = client.machines.update("lab-1", purpose="Smoke test")

	assert sent_to_machine(service) == {"purpose": {"title": "Smoke test"}}
	assert machine.name == "lab-1"


def test_an_empty_purpose_sends_null_to_clear_it(service: FakeService, client: EastIndiaClient) -> None:
	service.route("POST", "/v1/fleets/nightly/update", answering(FLEET_SUMMARY))

	client.fleets.update("nightly", purpose="")

	assert sent_to_fleet(service) == {"purpose": None}


def test_an_empty_stage_is_sent_to_end_the_stage(service: FakeService, client: EastIndiaClient) -> None:
	service.route("POST", "/v1/fleets/nightly/update", answering(FLEET_SUMMARY))

	client.fleets.update("nightly", stage="")

	assert sent_to_fleet(service) == {"stage": ""}


def test_counts_of_minus_one_and_zero_are_sent_and_an_omitted_option_is_not(service: FakeService, client: EastIndiaClient) -> None:
	service.route("POST", "/v1/machines/lab-1/update", answering(MACHINE_SUMMARY))

	client.machines.update("lab-1", progress=0, workload=-1)

	assert sent_to_machine(service) == {"progress": 0, "workload": -1}


def test_every_option_is_sent_under_its_member_name(service: FakeService, client: EastIndiaClient) -> None:
	service.route("POST", "/v1/machines/lab-1/update", answering(MACHINE_SUMMARY))

	client.machines.update("lab-1", purpose="Run", purpose_detail="Notes", stage="Run tests 2/2", workload=40, progress=12)

	assert sent_to_machine(service) == {
		"purpose": {"title": "Run", "detail": "Notes"},
		"stage": "Run tests 2/2",
		"workload": 40,
		"progress": 12,
	}


def test_the_purpose_routes_that_the_service_removed_are_no_longer_called(service: FakeService, client: EastIndiaClient) -> None:
	service.route("POST", "/v1/fleets/nightly/update", answering(FLEET_SUMMARY))

	client.fleets.update("nightly", progress=-1)

	assert [(request.method, request.path) for request in service.requests] == [("POST", "/v1/fleets/nightly/update")]
	assert not hasattr(client.fleets, "set_purpose")
	assert not hasattr(client.machines, "clear_purpose")


# Refusals by the service


def test_a_workload_conflict_raises_with_its_message_and_where_the_workload_is_held(service: FakeService, client: EastIndiaClient) -> None:
	error = {
		"code": "PROGRESS_CONFLICT",
		"message": "nightly holds the workload; send the machine's progress only",
		"fieldPath": "workload",
		"details": {"workloadOn": "fleet"},
	}
	service.route("POST", "/v1/machines/lab-1/update", answering(error, 409))

	with pytest.raises(EastIndiaApiError) as refused:
		client.machines.update("lab-1", progress=1, workload=10)

	assert refused.value.status_code == 409
	assert refused.value.code == ErrorCode.PROGRESS_CONFLICT
	assert refused.value.error is not None
	assert refused.value.error.message == "nightly holds the workload; send the machine's progress only"
	assert refused.value.error.details == {"workloadOn": WorkloadOn.FLEET}


def test_a_stage_on_a_machine_of_a_fleet_raises_invalid_request_with_its_field(service: FakeService, client: EastIndiaClient) -> None:
	error = {"code": "INVALID_REQUEST", "message": "The fleet's stage covers its machines.", "fieldPath": "stage", "details": None}
	service.route("POST", "/v1/machines/lab-1/update", answering(error, 400))

	with pytest.raises(EastIndiaApiError) as refused:
		client.machines.update("lab-1", stage="Run tests")

	assert refused.value.code == ErrorCode.INVALID_REQUEST
	assert refused.value.error is not None
	assert refused.value.error.field_path == "stage"


# Refusals before any request


@pytest.mark.parametrize(
	("options", "message"),
	[
		({}, "changes something"),
		({"purpose_detail": "Notes"}, "needs a purpose"),
		({"purpose": "", "purpose_detail": "Notes"}, "needs a purpose"),
		({"purpose": "two\nlines"}, "one line"),
		({"progress": -2}, "progress is an integer"),
		({"workload": -2}, "workload is an integer"),
		({"workload": 1.5}, "workload is an integer"),
		({"progress": True}, "progress is an integer"),
	],
)
def test_an_invalid_update_is_refused_before_anything_is_sent(
	service: FakeService, client: EastIndiaClient, options: dict[str, Any], message: str
) -> None:
	with pytest.raises(ValueError, match=message):
		client.fleets.update("nightly", **options)
	with pytest.raises(ValueError, match=message):
		client.machines.update("lab-1", **options)

	assert service.requests == []


# Records


def test_a_machine_outside_a_fleet_reads_its_progress(service: FakeService, client: EastIndiaClient) -> None:
	progress = {"stage": "Run tests 2/2", "progress": 12, "workload": 40, "updated": UPDATED}
	service.route("GET", "/v1/machines", answering([{**MACHINE_SUMMARY, "progress": progress}, MACHINE_SUMMARY]))

	reported, silent = client.machines.list()

	assert reported.progress is not None
	assert (reported.progress.stage, reported.progress.progress, reported.progress.workload) == ("Run tests 2/2", 12, 40)
	assert reported.progress.updated.microsecond == 123456
	assert silent.progress is None


def test_a_machine_with_progress_and_no_workload_reads_no_workload(service: FakeService, client: EastIndiaClient) -> None:
	progress = {"stage": None, "progress": 3, "workload": None, "updated": UPDATED}
	service.route("POST", "/v1/machines/lab-1/update", answering({**MACHINE_SUMMARY, "progress": progress}))

	machine = client.machines.update("lab-1", progress=3)

	assert machine.progress is not None
	assert (machine.progress.stage, machine.progress.progress, machine.progress.workload) == (None, 3, None)


@pytest.mark.parametrize(
	("progress", "expected"),
	[
		# The four rows of what a fleet shows: nothing, machines' progress only, a workload on the fleet, workloads on machines.
		(
			{"stage": None, "done": None, "total": None, "workloadOn": None, "openEnded": False, "updated": UPDATED},
			(None, None, None, False),
		),
		({"stage": None, "done": 7, "total": None, "workloadOn": None, "openEnded": False, "updated": UPDATED}, (7, None, None, False)),
		(
			{"stage": "Build", "done": 7, "total": 20, "workloadOn": "fleet", "openEnded": False, "updated": UPDATED},
			(7, 20, "fleet", False),
		),
		(
			{"stage": None, "done": 7, "total": 30, "workloadOn": "machines", "openEnded": True, "updated": UPDATED},
			(7, 30, "machines", True),
		),
	],
)
def test_a_fleet_reads_each_case_of_its_progress(
	service: FakeService, client: EastIndiaClient, progress: dict[str, Any], expected: tuple[int | None, int | None, str | None, bool]
) -> None:
	service.route("GET", "/v1/fleets", answering([{**FLEET_SUMMARY, "progress": progress}]))

	(fleet,) = client.fleets.list()

	assert fleet.progress is not None
	assert (fleet.progress.done, fleet.progress.total, fleet.progress.workload_on, fleet.progress.open_ended) == expected
	assert fleet.progress.stage == progress["stage"]
	assert fleet.progress.updated.microsecond == 123456


def test_a_fleet_with_no_progress_reads_none(service: FakeService, client: EastIndiaClient) -> None:
	service.route("GET", "/v1/fleets", answering([FLEET_SUMMARY]))

	(fleet,) = client.fleets.list()

	assert fleet.progress is None


def test_the_purpose_answers_carry_progress_and_stage_history_entries(service: FakeService, client: EastIndiaClient) -> None:
	history = [
		{"time": "2026-11-04T09:00:00.0000000Z", "action": "set", "title": "Nightly UI run", "detail": None, "setBy": "client"},
		{"time": "2026-11-04T10:00:00.0000000Z", "action": "stage", "stage": "Build", "done": 20, "total": 20, "setBy": "client"},
		{"time": "2026-11-04T11:00:00.0000000Z", "action": "stage", "stage": "Run tests", "done": None, "total": None, "setBy": "client"},
	]
	fleet_progress = {"stage": "Deploy", "done": None, "total": None, "workloadOn": None, "openEnded": False, "updated": UPDATED}
	machine_progress = {"stage": "Run tests 2/2", "progress": 1, "workload": 2, "updated": UPDATED}
	service.route("GET", "/v1/fleets/nightly/purpose", answering({"purpose": None, "progress": fleet_progress, "history": history}))
	service.route(
		"GET",
		"/v1/machines/lab-1/purpose",
		answering({"purpose": None, "progress": machine_progress, "history": [], "effective": None, "purposeSource": None}),
	)

	fleet = client.fleets.purpose("nightly")
	machine = client.machines.purpose("lab-1")

	assert fleet.progress is not None
	assert fleet.progress.stage == "Deploy"
	built, tested = fleet.history[1], fleet.history[2]
	assert built.action == PurposeAction.STAGE
	assert (built.stage, built.done, built.total, built.set_by, built.title) == ("Build", 20, 20, "client", None)
	assert (tested.stage, tested.done, tested.total) == ("Run tests", None, None)
	assert fleet.history[0].stage is None
	assert machine.progress is not None
	assert (machine.progress.progress, machine.progress.workload) == (1, 2)
