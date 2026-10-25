"""A lock per project, not one for the whole engine.

One global lock made an audit wait 11 to 12 minutes behind 409s that had nothing to do with what it asked
(ADR 0027). Now a change to a project — a generation, a commit, a discard, a restore — holds THAT project's
lock: two projects are worked on at once, a second change to the same project is refused with a 409 that
names it, and a run past the number that may go at once waits its turn and says its place.

The pipeline here is a stand-in that only waits: what is under test is who is let through, and when.
"""
from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from aibi import main
from aibi.store import Store


class _Parser:
    """Reads « <project>: anything » as a request about <project>, and counts how often it was asked."""
    name = "deterministic"

    def __init__(self) -> None:
        self.asked = 0

    def parse(self, prompt: str):
        self.asked += 1
        return SimpleNamespace(subject=prompt.split(":", 1)[0], prompt=prompt)


class _Pipeline:
    def __init__(self, parser) -> None:  # noqa: ANN001
        self.parser = parser
        self.read: dict[str, object] = {}
        self.release = threading.Event()
        self.barrier: threading.Barrier | None = None
        self.met: list[str] = []

    def execute(self, run, identity, edited=None):  # noqa: ANN001
        # what the pipeline reads is what the route read ahead: the parser is not asked twice
        self.read[run.id] = self.parser.parse(run.prompt)
        if self.barrier is not None:
            self.barrier.wait(timeout=10)          # BrokenBarrierError unless the other run is here at once
            self.met.append(run.id)
        self.release.wait(timeout=10)
        return SimpleNamespace(status="succeeded")


@pytest.fixture()
def service(policy, tmp_path: Path, monkeypatch):
    parser = _Parser()
    read_ahead = main._ReadAhead(parser)
    stand_in = SimpleNamespace(policy=policy, store=Store(tmp_path / "s.sqlite"), parser=read_ahead,
                               pipeline=_Pipeline(read_ahead), counted=parser)
    monkeypatch.setattr(main, "service", stand_in)
    monkeypatch.setattr(main, "PROJECT_LOCKS", main.ProjectLocks())
    monkeypatch.setattr(main, "RUNS", main.RunQueue(capacity=2))
    yield stand_in
    stand_in.pipeline.release.set()
    for thread in [t for t in threading.enumerate() if t.name.startswith("run-")]:
        thread.join(timeout=10)


@pytest.fixture()
def dev(policy):
    return policy.identify("dev.user")


def _generate(prompt: str, identity):  # noqa: ANN001
    response = main.Response()
    answer = main.generate(main.GenerateRequest(prompt=prompt), response, identity)
    return response.status_code, answer


def _join(answer: dict) -> None:
    """Wait for the run's thread — which may already have ended, when its pipeline had nothing to wait for."""
    for thread in [t for t in threading.enumerate() if t.name == f"run-{answer['run_id']}"]:
        thread.join(timeout=10)
        assert not thread.is_alive()


def test_two_generations_on_different_projects_run_at_the_same_time(service, dev):
    service.pipeline.barrier = threading.Barrier(2)
    service.pipeline.release.set()
    first = _generate("alpha: a dashboard of QoE by region", dev)
    second = _generate("beta: a dashboard of degraded users", dev)
    assert (first[0], second[0]) == (202, 202)
    assert (first[1]["project_id"], second[1]["project_id"]) == ("alpha", "beta")
    assert "queued" not in first[1] and "queued" not in second[1]
    _join(first[1])
    _join(second[1])
    # both were inside the pipeline together: the barrier let them through only as a pair
    assert sorted(service.pipeline.met) == sorted([first[1]["run_id"], second[1]["run_id"]])
    # each request was read once, when it arrived, and the pipeline was given that reading
    assert service.counted.asked == 2
    assert service.pipeline.read[first[1]["run_id"]].subject == "alpha"


def test_a_second_generation_on_the_same_project_is_refused_and_names_it(service, dev):
    first = _generate("alpha: a dashboard of QoE by region", dev)
    assert first[0] == 202
    with pytest.raises(main.HTTPException) as refused:
        _generate("alpha: the same dashboard again", dev)
    assert refused.value.status_code == 409
    assert "alpha" in refused.value.detail and first[1]["run_id"] in refused.value.detail
    # another project is not held up by it
    other = _generate("beta: a dashboard of degraded users", dev)
    assert other[0] == 202
    service.pipeline.release.set()
    _join(first[1])
    _join(other[1])
    # once the first run ended, the project is free again
    again = _generate("alpha: the same dashboard again", dev)
    assert again[0] == 202
    _join(again[1])


def test_a_run_past_the_number_that_may_go_at_once_waits_and_says_its_place(service, dev, monkeypatch):
    monkeypatch.setattr(main, "RUNS", main.RunQueue(capacity=1))
    first = _generate("alpha: a dashboard of QoE by region", dev)
    second = _generate("beta: a dashboard of degraded users", dev)
    third = _generate("gamma: a dashboard of active users", dev)
    assert "queued" not in first[1]
    assert (second[1]["queued"], second[1]["place"]) == (True, 1)
    assert (third[1]["queued"], third[1]["place"]) == (True, 2)
    polled = main.get_run(third[1]["run_id"], dev)
    # still `running` to a page that polls it, and where it stands in the queue
    assert polled["status"] == "running" and polled["place"] == 2
    service.pipeline.release.set()
    for answer in (first[1], second[1], third[1]):
        _join(answer)
    assert main.RUNS.place(third[1]["run_id"]) is None
    assert set(service.pipeline.read) == {first[1]["run_id"], second[1]["run_id"], third[1]["run_id"]}


def test_a_discard_of_a_busy_project_is_refused_with_its_name_and_others_go_on(service, dev, monkeypatch):
    for project_id in ("alpha", "beta"):
        service.store.save_project(project_id, {"project_id": project_id, "tenant": "default"}, "now")
    discarded = []
    monkeypatch.setattr(service, "lifecycle", SimpleNamespace(
        discard=lambda identity, project_id, request_id: discarded.append(project_id) or {"discarded": True}),
        raising=False)
    first = _generate("alpha: a dashboard of QoE by region", dev)
    with pytest.raises(main.HTTPException) as refused:
        main.discard("alpha", dev)
    assert refused.value.status_code == 409 and "alpha" in refused.value.detail
    assert main.discard("beta", dev) == {"discarded": True} and discarded == ["beta"]
    service.pipeline.release.set()
    _join(first[1])


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_lock_is_given_back_when_the_run_fails(service, dev):
    def fails(run, identity, edited=None):  # noqa: ANN001
        raise RuntimeError("the pipeline broke")
    service.pipeline.execute = fails
    first = _generate("alpha: a dashboard of QoE by region", dev)
    _join(first[1])
    assert main.PROJECT_LOCKS.holder("alpha") is None
    service.pipeline = _Pipeline(service.parser)
    service.pipeline.release.set()
    again = _generate("alpha: a dashboard of QoE by region", dev)
    assert again[0] == 202
    _join(again[1])


def test_a_refused_request_leaves_no_reading_behind(service, dev):
    prompt = "alpha: a dashboard of QoE by region"
    first = _generate(prompt, dev)
    with pytest.raises(main.HTTPException):
        _generate(prompt, dev)
    service.pipeline.release.set()
    _join(first[1])
    # the run that went through took its reading; the one refused did not leave one for a later run to take
    assert prompt not in service.parser._held
