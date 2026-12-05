"""Run the verified recorded task with Inspect and report its numeric results."""

from importlib.metadata import version
import math
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlsplit

from evalhub.adapter import (
    DefaultCallbacks,
    EnvironmentCardMetadata,
    EvaluationResult,
    FrameworkAdapter,
    JobPhase,
    JobResults,
    JobStatus,
    JobStatusUpdate,
    MessageInfo,
)
from inspect_ai import eval as inspect_eval

from recorded_contract import BENCHMARK_ID, PRIMARY_METRIC
from recorded_task import recorded

TASK_ARGS = {'archive_sha256', 'comparison_sha256', 'candidate', 'model_sha256'}
MAX_CASES = 256


def check_spec(config):
    callback = urlsplit(config.callback_url)
    if (
        callback.scheme != 'http'
        or callback.hostname not in ('localhost', '127.0.0.1', '::1')
        or callback.port is None
        or callback.username is not None
        or callback.password is not None
        or callback.path not in ('', '/')
        or callback.query
        or callback.fragment
    ):
        raise ValueError('Expected the local EvalHub reporting sidecar.')
    if (
        config.benchmark_id != BENCHMARK_ID
        or config.benchmark_index != 0
        or config.model.url
        or config.model.auth is not None
        or config.experiment_name is not None
        or config.exports is not None
    ):
        raise ValueError('Expected a recorded-only evaluation without downstream exports.')
    if (
        set(config.parameters) != TASK_ARGS
        or config.parameters['candidate'] != config.model.name
        or config.num_examples is None
        or not 1 <= config.num_examples <= MAX_CASES
    ):
        raise ValueError('Expected a pinned recorded candidate and its complete case count.')


class RecordedAdapter(FrameworkAdapter):
    def run_benchmark_job(self, config, callbacks):
        check_spec(config)
        start = time.monotonic()
        callbacks.report_status(JobStatusUpdate(status=JobStatus.RUNNING, phase=JobPhase.INITIALIZING))
        try:
            callbacks.report_status(JobStatusUpdate(status=JobStatus.RUNNING, phase=JobPhase.LOADING_DATA))
            task = recorded(**config.parameters)
            if len(task.dataset) != config.num_examples:
                raise ValueError('Review the recorded archive and requested case count.')
            callbacks.report_status(JobStatusUpdate(status=JobStatus.RUNNING, phase=JobPhase.RUNNING_EVALUATION))
            with TemporaryDirectory(prefix='trollm-recorded-logs-') as logs:
                (result,) = inspect_eval(
                    task,
                    model='none',
                    display='none',
                    max_tasks=1,
                    max_samples=1,
                    log_samples=False,
                    log_realtime=False,
                    log_dir=logs,
                )
            callbacks.report_status(JobStatusUpdate(status=JobStatus.RUNNING, phase=JobPhase.POST_PROCESSING))
            if (
                result.status != 'success'
                or result.eval.model not in ('none', 'none/none')
                or result.stats.model_usage
                or result.results is None
                or result.results.completed_samples != config.num_examples
                or len(result.results.scores) != 1
            ):
                raise ValueError('Inspect did not complete a model-free evaluation of the full candidate.')
            (score,) = result.results.scores
            if score.name != 'recorded_grade' or score.scored_samples != config.num_examples:
                raise ValueError('Inspect did not return the recorded scorer for every sample.')
            metrics = {f'{score.name}/{key}': metric.value for key, metric in score.metrics.items()}
            if PRIMARY_METRIC not in metrics or not all(math.isfinite(value) for value in metrics.values()):
                raise ValueError('Inspect did not return finite recorded metrics.')
            framework_version = version('inspect-ai')
            return JobResults(
                id=config.id,
                benchmark_id=config.benchmark_id,
                benchmark_index=config.benchmark_index,
                model_name=config.model.name,
                duration_seconds=time.monotonic() - start,
                overall_score=metrics[PRIMARY_METRIC],
                num_examples_evaluated=config.num_examples,
                results=[
                    EvaluationResult(metric_name=key, metric_value=value) for key, value in sorted(metrics.items())
                ],
                env_card=EnvironmentCardMetadata(framework_name='inspect-ai', framework_version=framework_version),
                additional_info={
                    **task.metadata,
                    'framework': 'inspect-ai',
                    'frameworkVersion': framework_version,
                    'modelGenerationCalls': 0,
                    'numExamplesEvaluated': config.num_examples,
                },
            )
        except Exception:
            callbacks.report_status(
                JobStatusUpdate(
                    status=JobStatus.FAILED,
                    error_message=MessageInfo(
                        message='Recorded evaluation failed.', message_code='recorded_evaluation_failed'
                    ),
                )
            )
            raise


def main():
    try:
        adapter = RecordedAdapter(job_spec_path='/meta/job.json')
        check_spec(adapter.job_spec)
        callbacks = DefaultCallbacks.from_adapter(adapter)
        callbacks.report_results(adapter.run_benchmark_job(adapter.job_spec, callbacks))
    except Exception:
        raise SystemExit('Recorded evaluation failed.') from None


if __name__ == '__main__':
    main()
