"""Inspect task for grading already-recorded responses with exact equality."""

from pathlib import Path
import sys

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import SampleScore, Score, metric, scorer
from inspect_ai.solver import solver

sys.path.insert(0, str(Path(__file__).resolve().parent))
from recorded import staged, totals  # noqa: E402

DATA_ROOT = Path('/test_data')


@solver
def no_generation():
    async def solve(state, generate):
        return state

    return solve


@metric
def coverage():
    def compute(scores: list[SampleScore]) -> float:
        return sum(sample.score.as_dict()['scoreable'] for sample in scores) / len(scores)

    return compute


@metric
def recorded_counts():
    def compute(scores: list[SampleScore]) -> dict[str, int | float]:
        counts = totals(sample.score.as_dict() for sample in scores)
        counts['confirmed_correct_of_planned'] = counts['correct'] / counts['planned']
        if counts['scoreable']:
            counts['accuracy'] = counts['correct'] / counts['scoreable']
        return counts

    return compute


@scorer(metrics=[coverage(), recorded_counts()])
def recorded_grade(archive_sha256: str, comparison_sha256: str, candidate: str, model_sha256: str):
    # Inspect serializes scorer arguments. Pass only pins and a stable candidate ID.
    source = staged(DATA_ROOT, archive_sha256, comparison_sha256, candidate, model_sha256)
    cases = {i: case for i, case in enumerate(source.cases, 1)}

    async def score(state, target):
        return Score(value=cases[state.sample_id].counts())

    return score


@task
def recorded(archive_sha256: str, comparison_sha256: str, candidate: str, model_sha256: str):
    source = staged(DATA_ROOT, archive_sha256, comparison_sha256, candidate, model_sha256)
    return Task(
        dataset=[Sample(id=i, input='Grade one recorded case.') for i in range(1, len(source.cases) + 1)],
        solver=no_generation(),
        scorer=recorded_grade(archive_sha256, comparison_sha256, candidate, model_sha256),
        metadata=source.provenance,
    )
