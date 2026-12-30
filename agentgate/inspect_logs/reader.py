"""Reads one Inspect AI log (`.eval` or `.json`) into an `InspectRun`.

`inspect_ai` is imported inside `read_run` only: it's an optional extra and slow to import.

Sample summaries would be the cheapest source, but they can't be used: Inspect cuts long inputs
and targets in them (so two different questions could look the same) and leaves out whether a
sample was invalidated. The samples themselves are read instead, without their heavy fields
(messages, events, ...): Inspect skips those while parsing an `.eval` file, so they never reach
memory. A `.json` log is one document and Inspect always loads all of it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentgate.inspect_logs.model import EpochScore, InspectLogError, InspectRun, InspectSample

if TYPE_CHECKING:
    from inspect_ai.log import EvalLog, EvalSample
    from inspect_ai.log._log import EvalScorer  # not exported
    from inspect_ai.scorer import Score

# Everything large in a sample that a comparison doesn't need.
SKIPPED_FIELDS = frozenset(
    {
        "messages",
        "output",
        "events",
        "events_data",
        "timelines",
        "store",
        "attachments",
        "error_retries",
        "metadata",
    }
)
# What makes a message the same question. The rest (id, source, ...) can differ in every run.
MESSAGE_FIELDS = frozenset({"role", "content", "tool_calls", "tool_call_id", "function"})
# Inspect's own scorers that grade with a model: `model`, else the role, else the model under test.
MODEL_GRADED = frozenset({"model_graded_qa", "model_graded_fact"})
# Inspect's own scorers that never call a model, so the eval's model roles don't matter to them.
NO_MODEL = frozenset({"answer", "choice", "exact", "f1", "includes", "match", "math", "pattern"})
# Generate settings of a grader that change how it is called, not what it answers.
CALL_SETTINGS = frozenset(
    {
        "adaptive_connections",
        "attempt_timeout",
        "batch",
        "cache",
        "cache_prompt",
        "extra_headers",
        "max_connections",
        "max_retries",
        "max_transient_retries",
        "stream_idle_timeout",
        "timeout",
    }
)


def read_run(path: str | Path, *, scorer: str | None = None, key: str | None = None) -> InspectRun:
    """One finished log, reduced to its scores. `scorer` picks the score when a log has several,
    `key` the entry when the score's value is a dict. Raises InspectLogError."""
    log = _load(Path(path))
    samples = log.samples or []
    name = _choose_scorer(path, log, scorer)
    _check_key(path, samples, name, key)
    spec = log.eval
    return InspectRun(
        path=str(path),
        eval_id=spec.eval_id,
        task=spec.task,
        task_version=str(spec.task_version),
        model=spec.model,
        dataset=spec.dataset.name,
        created=str(spec.created),
        scorer=name,
        scorer_key=key,
        scorer_fingerprint=_fingerprint(log, name),
        task_args={arg: _stable_json(value) for arg, value in spec.task_args.items()},
        epochs=spec.config.epochs or 1,
        git_commit=spec.revision.commit if spec.revision else None,
        inspect_version=spec.packages.get("inspect_ai"),
        samples=_read_samples(path, samples, name, key),
    )


def _load(path: Path) -> EvalLog:
    """The log with its samples, or an InspectLogError if it isn't a complete, valid run."""
    try:
        from inspect_ai.log import read_eval_log
        from inspect_ai.log._log import EvalScorer
    except ImportError as exc:
        # Some releases of inspect-ai stop importing when a dependency of theirs moves on.
        found = exc.name is not None and exc.name.split(".")[0] != "inspect_ai"
        problem = f"inspect-ai can't be imported ({exc})" if found else "inspect-ai is missing"
        raise InspectLogError(f'{problem}: pip install --upgrade "agentgate-ci[inspect]"') from None
    if "score_name" not in EvalScorer.model_fields:
        # Older releases drop this field from newer logs: the wrong scorer would be compared.
        raise InspectLogError(
            'inspect-ai is older than 0.3.295: pip install --upgrade "agentgate-ci[inspect]"'
        )

    if path.is_dir():
        raise InspectLogError(f"{path}: is a directory, not an Inspect log file")
    if not path.is_file():
        raise InspectLogError(f"{path}: no such file")
    if path.suffix not in (".eval", ".json"):
        raise InspectLogError(f"{path}: not an Inspect log (expected a .eval or .json file)")
    try:
        log = read_eval_log(path, exclude_fields=set(SKIPPED_FIELDS))
    except Exception as exc:  # a broken file fails in many ways: zip, JSON, schema, encoding
        lines = str(exc).splitlines()
        detail = f": {lines[0][:200]}" if lines else ""
        raise InspectLogError(
            f"{path}: not a readable Inspect log ({type(exc).__name__}{detail})"
        ) from None

    if log.status != "success":
        raise InspectLogError(
            f"{path}: the eval did not finish (status {log.status!r}), so its scores are partial"
        )
    if log.invalidated:
        raise InspectLogError(f"{path}: the log has invalidated samples; re-run them first")
    if not log.samples:
        raise InspectLogError(f"{path}: the log has no samples (header only, or run without them)")
    return log


# --- which score ---


def _choose_scorer(path: str | Path, log: EvalLog, wanted: str | None) -> str:
    names = sorted({name for sample in log.samples or [] for name in sample.scores or {}})
    if not names and any(sample.error for sample in log.samples or []):
        # Every sample died before scoring. The header still says what would have scored them,
        # and the comparison can then report the errors.
        names = sorted(_scorers_by_score_name(log))
    if not names:
        raise InspectLogError(f"{path}: the log has no scores")
    listed = ", ".join(names)
    if wanted is not None:
        if wanted not in names:
            raise InspectLogError(f"{path}: no score named {wanted!r} (the log has: {listed})")
        return wanted
    if len(names) > 1:
        raise InspectLogError(f"{path}: the log has several scores, choose a scorer: {listed}")
    return names[0]


def _check_key(path: str | Path, samples: Iterable[EvalSample], name: str, key: str | None) -> None:
    keys: set[str] = set()
    plain = False
    for sample in samples:
        score = (sample.scores or {}).get(name)
        if score is None:
            continue
        if isinstance(score.value, Mapping):
            keys.update(score.value)
        elif not _is_nan(score.value):  # NaN is Inspect's "unscored", for any kind of score
            plain = True
    listed = ", ".join(sorted(keys))
    if key is None and keys:
        raise InspectLogError(f"{path}: score {name!r} has several values, choose a key: {listed}")
    if key is not None and keys and key not in keys:
        raise InspectLogError(f"{path}: score {name!r} has no key {key!r} (it has: {listed})")
    if key is not None and plain and not keys:
        raise InspectLogError(f"{path}: score {name!r} is a single value, so it has no key {key!r}")


# --- samples ---


def _read_samples(
    path: str | Path, samples: Iterable[EvalSample], name: str, key: str | None
) -> tuple[InspectSample, ...]:
    from inspect_ai.scorer import value_to_float

    to_float = value_to_float()
    epochs: dict[str, dict[int, EpochScore]] = {}
    hashes: dict[str, str] = {}
    for sample in samples:
        sample_id = _sample_id(sample.id)
        where = f"{path}: sample {sample_id}, epoch {sample.epoch}"
        seen = epochs.setdefault(sample_id, {})
        if sample.epoch in seen:
            raise InspectLogError(f"{where}: is in the log twice")
        content = _content_hash(sample)
        if hashes.setdefault(sample_id, content) != content:
            raise InspectLogError(f"{where}: its input, choices or target differ between epochs")
        seen[sample.epoch] = _epoch_score(where, sample, name, key, to_float)
    return tuple(
        InspectSample(
            sample_id=sample_id,
            content_hash=hashes[sample_id],
            epochs=tuple(epochs[sample_id][epoch] for epoch in sorted(epochs[sample_id])),
        )
        for sample_id in sorted(epochs)
    )


def _sample_id(raw: int | str) -> str:
    """1 -> `1`, "1" -> `"1"`, "geo-1" -> `geo-1`: quoted only when it could be mistaken."""
    if isinstance(raw, str) and (re.fullmatch(r"-?\d+", raw) or raw.startswith('"')):
        return json.dumps(raw)
    return str(raw)


def _content_hash(sample: EvalSample) -> str:
    question = sample.input
    content = {
        "input": question
        if isinstance(question, str)
        else [
            message.model_dump(mode="json", include=set(MESSAGE_FIELDS), exclude_none=True)
            for message in question
        ],
        "choices": sample.choices,
        "target": sample.target,
    }
    return hashlib.sha256(_stable_json(content).encode()).hexdigest()


def _epoch_score(
    where: str,
    sample: EvalSample,
    name: str,
    key: str | None,
    to_float: Callable[[Any], float],
) -> EpochScore:
    # An error wins over a score. With `score_on_error` (or when one of several scorers crashed)
    # Inspect stores a score too and counts it in its metrics, but it still counts the sample as
    # an error for `fail_on_error`. That score describes a run that was cut short, so it must not
    # pass as a measurement; the comparison's missing-as-zero check covers these samples.
    if sample.error is not None:
        return EpochScore(epoch=sample.epoch, state="errored")
    score = (sample.scores or {}).get(name)
    # The log's `invalidated` flag was checked already; a sample can be marked without it.
    if sample.invalidation is not None or score is None:
        return EpochScore(epoch=sample.epoch, state="unscored")
    value = _score_value(where, score, key, to_float)
    if value is None:
        return EpochScore(epoch=sample.epoch, state="unscored")
    return EpochScore(epoch=sample.epoch, state="scored", value=value)


def _score_value(
    where: str, score: Score, key: str | None, to_float: Callable[[Any], float]
) -> float | None:
    """The score as Inspect's metrics would read it, or None when it is unscored."""
    raw: Any = score.value
    if _is_nan(raw):
        return None
    if key is not None:
        if not isinstance(raw, Mapping):
            raise InspectLogError(f"{where}: the score is a single value, so it has no key {key!r}")
        raw = raw.get(key)
        if raw is None or _is_nan(raw):  # Inspect reads a None entry as unscored
            return None
    if isinstance(raw, str) and not _is_known_text(raw):
        # Inspect's value_to_float only logs a warning here and returns 0: a wrong answer.
        raise InspectLogError(f"{where}: score {raw[:80]!r} is not a number or a known grade")
    if not isinstance(raw, str | int | float):
        raise InspectLogError(f"{where}: a {type(raw).__name__} score can't be compared")
    value = to_float(raw)
    if not 0 <= value <= 1:
        raise InspectLogError(
            f"{where}: score {value:g} is outside 0 to 1 (only 0-1, higher is better, is supported)"
        )
    return value


def _is_nan(value: Any) -> bool:
    return isinstance(value, float) and math.isnan(value)


def _is_known_text(text: str) -> bool:
    """Whether Inspect's value_to_float converts this text, rather than falling back to 0."""
    if text in ("C", "I", "P", "N") or text.lower() in ("yes", "no", "true", "false"):
        return True
    try:
        return math.isfinite(float(text))
    except ValueError:
        return False


# --- what produced the score ---


def _scorers_by_score_name(log: EvalLog) -> dict[str, EvalScorer]:
    """The header's scorers by the name their scores have in the samples.

    Same rule as Inspect: the recorded name if there is one, else the scorer's name with a
    number added when it is taken (match, match1, ...)."""
    scorers = log.eval.scorers or []
    taken = {scorer.score_name for scorer in scorers if scorer.score_name}
    found: dict[str, EvalScorer] = {}
    for scorer in scorers:
        name = scorer.score_name or scorer.name
        count = 0
        while not scorer.score_name and name in taken:
            count += 1
            name = f"{scorer.name}{count}"
        taken.add(name)
        found[name] = scorer
    return found


def _fingerprint(log: EvalLog, score_name: str) -> str:
    """Stable JSON of the scorer, its options and everything the log says about its grader.

    The model under test is left out, except where it is the grader: a model-graded scorer with
    no `model` and no bound role grades with the model under test. The log's header doesn't say
    so, but two models then had two different graders, and their scores can't be compared."""
    scorer = _scorers_by_score_name(log).get(score_name)
    name = scorer.name if scorer else score_name  # a solver can also write scores itself
    options = (scorer.options if scorer else None) or {}
    fingerprint = {
        "scorer": name,
        "options": _without_call_settings(options),
        "grader": _header_grader(log, name, options),
        "graded_by": _recorded_graders(log, score_name),
    }
    return _stable_json({field: value for field, value in fingerprint.items() if value})


def _header_grader(log: EvalLog, name: str, options: Mapping[str, Any]) -> Any:
    if name in NO_MODEL:
        return None
    roles = {
        role: _without_call_settings(
            [model.model_dump(mode="json", exclude_none=True) for model in bound]
            if isinstance(bound, list)
            else bound.model_dump(mode="json", exclude_none=True)
        )
        for role, bound in (log.eval.model_roles or {}).items()
    }
    if name not in MODEL_GRADED:
        return roles  # any of them may be the grader
    if options.get("model") is not None:
        return None  # it beats the role, and it is in the options already
    role = options.get("model_role", "grader")
    if isinstance(role, Mapping):  # a ModelRole
        role = role.get("name")
    return roles.get(role) or {"model_under_test": log.eval.model}


def _recorded_graders(log: EvalLog, score_name: str) -> list[str]:
    """Models that wrote the grades, from the grading messages Inspect's model-graded scorers
    keep with each score. This also catches what the header misses: a custom scorer around
    `model_graded_qa`, and a log scored again (`inspect score`) with another grader."""
    models: set[str] = set()
    for sample in log.samples or []:
        score = (sample.scores or {}).get(score_name)
        grading = (score.metadata or {}).get("grading") if score else None
        for message in grading if isinstance(grading, list) else []:
            model = message.get("model") if isinstance(message, Mapping) else None
            if isinstance(model, str):
                models.add(model)
    return sorted(models)


def _without_call_settings(value: Any) -> Any:
    """`value` with each model reduced to its name and the settings that affect its answers."""
    if isinstance(value, Mapping):
        if "model" in value and isinstance(value.get("config"), Mapping):
            config = {
                setting: given
                for setting, given in value["config"].items()
                if given is not None and setting not in CALL_SETTINGS
            }
            return {"model": value["model"], "config": config}
        return {name: _without_call_settings(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_without_call_settings(item) for item in value]
    return value


def _stable_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
