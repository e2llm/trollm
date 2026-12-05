"""Run the authored, tool-free case pack through EvalHub's Inspect AI adapter."""

import asyncio
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import CORRECT, INCORRECT, Score, accuracy, scorer
from inspect_ai.solver import solver

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'integrations' / 'evidence'))
from protocol import case_text, document as json_object, evalhub_task_profile, label, load_pack, uint

PREFIX = 'TROLLM_INSPECT_CASE '
MODEL = 'qwen3.5-0.8b-q4_k_m'
GENERATION = {'max_tokens': 64, 'temperature': 0.0, 'top_p': 1.0, 'seed': 42, 'stream': False}
REQUEST_TIMEOUT_SECONDS = 20
MAX_RESPONSE_BYTES = 128 * 1024
ADAPTER_STDOUT = '/proc/1/fd/1'
SYNTHETIC_LOG_PACK_SHA256 = 'dda4fb6b29235691afc334281944f6e30a39a4690ec78c2c237cb87403a95754'


def complete(query, endpoint, token, model_alias, generation=GENERATION, timeout=REQUEST_TIMEOUT_SECONDS):
    """Send the exact query as one user message through EvalHub's model proxy."""
    payload = {'model': model_alias, 'messages': [{'role': 'user', 'content': query}], **generation}
    conn = HTTPConnection(endpoint.hostname, endpoint.port, timeout=timeout)
    try:
        conn.request('POST', endpoint.path.rstrip('/') + '/chat/completions', json.dumps(payload),
                     {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
        with conn.getresponse() as reply:
            body = reply.read(MAX_RESPONSE_BYTES + 1)
            if reply.status != 200 or len(body) > MAX_RESPONSE_BYTES:
                return {'outcome': 'error', 'httpStatus': reply.status}
        document = json_object(body)
        choice = document['choices'][0]
        content = choice['message']['content']
        if document['model'] != model_alias or not isinstance(content, str):
            return {'outcome': 'error'}
        case_text(content, empty=True)
        finish = choice.get('finish_reason')
        if finish != 'stop':
            outcome = 'timeout' if finish == 'timeout' else 'error'
            return {'outcome': outcome, 'finishReason': finish}
        usage = document.get('usage')
        usage = usage if isinstance(usage, dict) else {}
        return {'outcome': 'response', 'response': content, 'model': document['model'],
                'finishReason': finish,
                'inputTokens': usage.get('prompt_tokens') if uint(usage.get('prompt_tokens')) else None,
                'outputTokens': usage.get('completion_tokens') if uint(usage.get('completion_tokens')) else None}
    except TimeoutError:
        return {'outcome': 'timeout'}
    except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError):
        return {'outcome': 'error'}
    finally:
        conn.close()


def request_options(profile_json, profile_sha256):
    if profile_json is None and profile_sha256 is None:
        return GENERATION, REQUEST_TIMEOUT_SECONDS
    profile = evalhub_task_profile(profile_json, profile_sha256)
    generation = {'max_tokens': profile['maxTokens'], 'temperature': profile['temperature'],
                  'top_p': profile['topP'], 'stream': False}
    if profile['seed'] is not None:
        generation['seed'] = profile['seed']
    return generation, profile['requestTimeoutSeconds']


@solver
def local_completion(model_alias: str, generation: dict, timeout: int):
    base_url = os.environ['OPENAI_BASE_URL']
    endpoint = urlsplit(base_url)
    if (endpoint.scheme != 'http' or endpoint.hostname not in ('localhost', '127.0.0.1')
            or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment):
        raise ValueError('Expected the local EvalHub model proxy.')
    token = os.environ['OPENAI_API_KEY']
    sequential = asyncio.Lock()

    async def solve(state, generate):
        async with sequential:
            state.metadata['attempt'] = await asyncio.to_thread(
                complete, state.input_text, endpoint, token, model_alias, generation, timeout)
        return state

    return solve


@scorer(metrics=[accuracy()])
def exact_text(write_adapter_log: bool):
    async def score(state, target):
        attempt = state.metadata['attempt']
        correct = attempt['outcome'] == 'response' and attempt['response'] == target.text
        if write_adapter_log:
            record = {'caseId': state.sample_id, 'correct': correct, **attempt}
            line = (PREFIX + json.dumps(record, ensure_ascii=True, sort_keys=True) + '\n').encode('ascii')
            # This provider captures successful child stdout and removes the Inspect log.
            # The job-owned adapter's own container log is collected before pod deletion.
            with open(ADAPTER_STDOUT, 'ab', buffering=0) as adapter_log:
                if adapter_log.write(line) != len(line):
                    raise OSError('Incomplete case receipt.')
        return Score(value=CORRECT if correct else INCORRECT, answer=attempt.get('response'))

    return score


@task
def disambiguation(case_pack_sha256: str, write_adapter_log: bool = False, model_alias: str = MODEL,
                   request_profile_json: str | dict | None = None, request_profile_sha256: str | None = None):
    label(model_alias)
    generation, timeout = request_options(request_profile_json, request_profile_sha256)
    pack, digest = load_pack(ROOT / 'cases.json')
    if digest != case_pack_sha256 or not 1 <= len(pack['cases']) <= 32:
        raise ValueError('Case pack does not match the reviewed bounded input.')
    if write_adapter_log:
        if digest != SYNTHETIC_LOG_PACK_SHA256:
            raise ValueError('The adapter log is restricted to the reviewed synthetic case pack.')
        with open(ADAPTER_STDOUT, 'ab', buffering=0):
            pass
    return Task(
        dataset=[Sample(id=case['id'], input=case['query'], target=case['reference'])
                 for case in pack['cases']],
        solver=local_completion(model_alias, generation, timeout),
        scorer=exact_text(write_adapter_log),
    )
