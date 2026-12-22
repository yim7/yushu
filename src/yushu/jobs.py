from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import IO

from .book_analysis import (
    apply_book_analysis,
    build_book_analysis_pack,
    ensure_book_analysis_capacity,
)
from .llm import ModelCallError, ModelClient, ModelResult, client_from_environment
from .storage import Storage
from .translation import (
    TranslationValidationError,
    build_chunk_context,
    build_context_pack,
    build_translation_repair_context,
    merge_chunk_payloads,
    merge_translation_repair_payload,
    plan_translation_chunks,
    restore_chunk_payload,
    translation_analysis,
    validate_translation_result,
)

MAX_TRANSLATION_REPAIR_ATTEMPTS = 2
TRANSLATION_CHECKPOINT_FORMAT_VERSION = "translation-chunk-checkpoint-v1"
TRANSLATION_PROFILE_VERSION = "prototype-v0"
CHUNK_COOLDOWN_EVERY_REQUESTS = 1
REPAIRABLE_TRANSLATION_VALIDATION_CODES = frozenset(
    {
        "empty_translation",
        "inline_token_policy",
        "table_shape",
        "term_marker_policy",
        "translation_content_policy",
    }
)

_TranslateRequest = Callable[[dict[str, object]], ModelResult]


class _WorkerStoppingError(RuntimeError):
    """worker 在可安全恢复的分块边界停止。"""


class WorkerOwnershipError(RuntimeError):
    """当前数据库已经由另一个 worker 实例负责执行任务。"""


class JobWorker:
    def __init__(
        self,
        storage: Storage,
        client_factory: Callable[[], ModelClient] | None = None,
        *,
        poll_seconds: float = 0.5,
        gateway_cooldown_seconds: float | None = None,
        chunk_cooldown_seconds: float | None = None,
        cooldown_waiter: Callable[[float], bool | None] | None = None,
    ) -> None:
        self.storage = storage
        self.client_factory = client_factory or client_from_environment
        self.poll_seconds = poll_seconds
        self.gateway_cooldown_seconds = (
            _gateway_cooldown_seconds()
            if gateway_cooldown_seconds is None
            else gateway_cooldown_seconds
        )
        if self.gateway_cooldown_seconds < 0:
            raise ValueError("gateway_cooldown_seconds 不能小于 0")
        self.chunk_cooldown_seconds = (
            _chunk_cooldown_seconds() if chunk_cooldown_seconds is None else chunk_cooldown_seconds
        )
        if self.chunk_cooldown_seconds < 0:
            raise ValueError("chunk_cooldown_seconds 不能小于 0")
        self._cooldown_until = 0.0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._cooldown_waiter = cooldown_waiter or self._stop.wait
        self._thread: threading.Thread | None = None
        self._ownership_handle: IO[str] | None = None
        self._ownership_guard = threading.Lock()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._acquire_ownership()
        self._stop.clear()
        try:
            self.storage.recover_interrupted_jobs()
            self._thread = threading.Thread(target=self._run, name="yushu-worker", daemon=True)
            self._thread.start()
        except BaseException:
            self._thread = None
            self._release_ownership()
            raise

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()
            self._thread = None

    def notify(self) -> None:
        self._wake.set()

    def process_next_job(self) -> bool:
        with self._direct_ownership():
            return self._process_next_job_owned()

    def _process_next_job_owned(self) -> bool:
        if self._cooldown_remaining() > 0:
            return False
        job = self.storage.claim_next_job()
        if job is None:
            return False
        self._process_claimed_job(job)
        return True

    def process_job(self, job_id: str) -> None:
        with self._direct_ownership():
            self._process_claimed_job(self.storage.claim_job(job_id))

    @contextmanager
    def _direct_ownership(self) -> Iterator[None]:
        self._acquire_ownership()
        self._stop.clear()
        try:
            self.storage.recover_interrupted_jobs()
            yield
        finally:
            self._release_ownership()

    def _acquire_ownership(self) -> None:
        lock_path = self.storage.database_path.with_name(
            f"{self.storage.database_path.name}.worker.lock"
        )
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("a+", encoding="utf-8")
        with self._ownership_guard:
            if self._ownership_handle is not None:
                handle.close()
                raise WorkerOwnershipError("这个 worker 已经在执行任务")
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                handle.close()
                raise WorkerOwnershipError(
                    f"已有 worker 正在使用数据库：{self.storage.database_path}"
                ) from exc
            self._ownership_handle = handle

    def _release_ownership(self) -> None:
        with self._ownership_guard:
            handle = self._ownership_handle
            self._ownership_handle = None
        if handle is None:
            return
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def _process_claimed_job(self, job: dict[str, object]) -> None:
        job_id = str(job["id"])
        try:
            client = self.client_factory()
            if job["kind"] == "translate_section":
                self._translate_section(
                    job_id,
                    str(job["target_id"]),
                    client,
                    self._guard_translation_requests(client),
                )
            elif job["kind"] == "translate_book":
                self._translate_book(job_id, client, self._guard_translation_requests(client))
            elif job["kind"] == "analyse_book":
                self._analyse_book(job_id, str(job["target_id"]), client)
            else:
                raise RuntimeError(f"未知任务类型：{job['kind']}")
        except _WorkerStoppingError:
            # 保留 running 状态和检查点；唯一 worker 下次启动时显式恢复为 queued。
            return
        except Exception as exc:  # 任务边界必须把失败持久化，不能杀死 worker
            self.storage.fail_job(job_id, str(exc))
            if _retry_exhausted(exc):
                self._cooldown_until = max(
                    self._cooldown_until,
                    time.monotonic() + self.gateway_cooldown_seconds,
                )

    def _translate_section(
        self,
        job_id: str,
        section_id: str,
        client: ModelClient,
        translate_request: _TranslateRequest,
    ) -> None:
        translations, analysis, source = self._translate_section_payload(
            job_id, section_id, client, translate_request
        )
        self.storage.complete_translation_job(
            job_id,
            translations,
            analysis=analysis,
            source=source,
            profile_version=TRANSLATION_PROFILE_VERSION,
        )

    def _translate_book(
        self,
        job_id: str,
        client: ModelClient,
        translate_request: _TranslateRequest,
    ) -> None:
        while True:
            job = self.storage.get_job(job_id)
            if job["status"] != "running":
                return
            state = job.get("state")
            if not isinstance(state, dict):
                raise RuntimeError("整书翻译任务状态损坏")
            section_ids = state.get("section_ids")
            next_index = state.get("next_index")
            if not isinstance(section_ids, list) or not isinstance(next_index, int):
                raise RuntimeError("整书翻译任务状态损坏")
            if next_index >= len(section_ids):
                self.storage.finish_job(job_id)
                return

            section_id = str(section_ids[next_index])
            section = self.storage.get_section(section_id)
            try:
                translations, analysis, source = self._translate_section_payload(
                    job_id, section_id, client, translate_request
                )
                advanced = self.storage.complete_book_translation_section(
                    job_id,
                    section_id,
                    translations,
                    analysis=analysis,
                    source=source,
                    profile_version=TRANSLATION_PROFILE_VERSION,
                )
            except _WorkerStoppingError:
                raise
            except Exception as exc:
                raise RuntimeError(
                    f"第 {next_index + 1}/{len(section_ids)} 章"
                    f"《{section['title']}》翻译失败：{exc}"
                ) from exc
            if advanced["status"] != "running":
                return

    def _translate_section_payload(
        self,
        job_id: str,
        section_id: str,
        client: ModelClient,
        translate_request: _TranslateRequest,
    ) -> tuple[list[dict[str, str]], dict[str, object], str]:
        context = build_context_pack(self.storage, section_id)
        job_state = self.storage.get_job(job_id).get("state", {})
        if job_state.get("mode") == "missing":
            selected = job_state.get("missing_block_ids", [])
            still_missing = {block["id"] for block in self.storage.get_section_blocks(section_id)
                             if block["translatable"] and block["translation_revision_id"] is None}
            if not set(selected).issubset(still_missing):
                raise RuntimeError("原补译块已有新修订，停止补译以保留现有成果")
            context["blocks"] = [block for block in context["blocks"]
                                 if block["source_block_id"] in selected]
            if [block["source_block_id"] for block in context["blocks"]] != selected:
                raise RuntimeError("原补译任务的块清单已失效，请核查源结构")
            for term in context["term_decisions"]:
                if term.get("first_source_block_id") not in selected:
                    term["marker_policy"] = "chinese_only"
                    term.pop("required_first_rendering", None)
                    term.pop("first_source_block_id", None)
        chunks = plan_translation_chunks(
            context,
            max_output_tokens=client.max_output_tokens,
            context_window_tokens=client.context_window_tokens,
        )
        payloads: list[dict[str, object]] = []
        previous_chunk_summary = ""
        final_source = _qualified_model(client, client.model)
        checkpoints = self.storage.load_translation_chunk_checkpoints(job_id, section_id)
        for index, chunk in enumerate(chunks):
            chunk_context, aliases = build_chunk_context(
                context,
                chunk,
                chunk_index=index,
                chunk_count=len(chunks),
                previous_chunk_summary=previous_chunk_summary,
            )
            request_fingerprint = _translation_chunk_fingerprint(client, chunk_context)
            restored: dict[str, object] | None = None
            if index < len(checkpoints):
                checkpoint = checkpoints[index]
                if (
                    int(checkpoint["chunk_count"]) == len(chunks)
                    and str(checkpoint["request_fingerprint"]) == request_fingerprint
                ):
                    try:
                        cached_payload = checkpoint["payload"]
                        if not isinstance(cached_payload, dict):
                            raise ValueError("检查点 payload 不是对象")
                        wire_payload = _alias_chunk_payload(cached_payload, aliases)
                        validate_translation_result(chunk_context, wire_payload)
                        restored = restore_chunk_payload(wire_payload, aliases)
                    except Exception:
                        self.storage.discard_translation_chunk_checkpoints(
                            job_id, section_id, from_chunk_index=index
                        )
                        checkpoints = checkpoints[:index]
                    else:
                        final_source = str(checkpoint["accepted_model"])
                else:
                    self.storage.discard_translation_chunk_checkpoints(
                        job_id, section_id, from_chunk_index=index
                    )
                    checkpoints = checkpoints[:index]

            if restored is not None:
                payloads.append(restored)
                raw_summary = restored.get("chapter_summary")
                previous_chunk_summary = raw_summary.strip() if isinstance(raw_summary, str) else ""
                continue

            result: ModelResult | None = None
            try:
                result = translate_request(chunk_context)
            except _WorkerStoppingError:
                raise
            except Exception as exc:
                error = f"第 {index + 1}/{len(chunks)} 块翻译失败：{exc}"
                self._record_translation_exception(job_id, client, exc, error=error)
                raise RuntimeError(error) from exc

            accepted_payload = result.payload
            try:
                validate_translation_result(chunk_context, accepted_payload)
            except TranslationValidationError as exc:
                error = f"第 {index + 1}/{len(chunks)} 块初译校验失败：{exc}"
                self._record_translation_result(job_id, client, result, error=error)
                self._raise_if_stopping()
                if exc.code not in REPAIRABLE_TRANSLATION_VALIDATION_CODES or not exc.block_ids:
                    raise RuntimeError(error) from exc
                try:
                    (
                        accepted_payload,
                        accepted_result,
                    ) = self._repair_translation_payload(
                        job_id,
                        client,
                        translate_request,
                        chunk_context,
                        accepted_payload,
                        exc,
                    )
                except _WorkerStoppingError:
                    raise
                except Exception as repair_exc:
                    repair_error = f"第 {index + 1}/{len(chunks)} 块翻译失败：{repair_exc}"
                    raise RuntimeError(repair_error) from repair_exc
            except Exception as exc:
                error = f"第 {index + 1}/{len(chunks)} 块翻译失败：{exc}"
                self._record_translation_result(job_id, client, result, error=error)
                raise RuntimeError(error) from exc
            else:
                accepted_result = result

            try:
                restored = restore_chunk_payload(accepted_payload, aliases)
                accepted_model = _qualified_model(client, accepted_result.model)
                self.storage.save_translation_chunk_checkpoint(
                    job_id=job_id,
                    section_id=section_id,
                    chunk_index=index,
                    chunk_count=len(chunks),
                    request_fingerprint=request_fingerprint,
                    payload=restored,
                    accepted_model=accepted_model,
                    input_tokens=accepted_result.input_tokens,
                    output_tokens=accepted_result.output_tokens,
                    duration_ms=accepted_result.duration_ms,
                    attempt_count=accepted_result.attempt_count,
                    http_status=accepted_result.http_status,
                    request_id=accepted_result.request_id,
                )
            except Exception as exc:
                error = f"第 {index + 1}/{len(chunks)} 块检查点保存失败：{exc}"
                self._record_translation_result(job_id, client, accepted_result, error=error)
                raise RuntimeError(error) from exc
            final_source = accepted_model
            payloads.append(restored)
            raw_summary = restored.get("chapter_summary")
            previous_chunk_summary = raw_summary.strip() if isinstance(raw_summary, str) else ""

        payload = merge_chunk_payloads(payloads)
        try:
            translations = validate_translation_result(context, payload)
        except TranslationValidationError as exc:
            if exc.code not in REPAIRABLE_TRANSLATION_VALIDATION_CODES or not exc.block_ids:
                raise
            self._raise_if_stopping()
            payload, repair_result = self._repair_translation_payload(
                job_id,
                client,
                translate_request,
                context,
                payload,
                exc,
            )
            self._record_translation_result(
                job_id,
                client,
                repair_result,
                error=None,
            )
            final_source = _qualified_model(client, repair_result.model)
            translations = validate_translation_result(context, payload)
        return (
            translations,
            translation_analysis(payload),
            final_source,
        )

    def _repair_translation_payload(
        self,
        job_id: str,
        client: ModelClient,
        translate_request: _TranslateRequest,
        chunk_context: dict[str, object],
        rejected_payload: dict[str, object],
        validation_error: TranslationValidationError,
    ) -> tuple[dict[str, object], ModelResult]:
        current_payload = rejected_payload
        current_error = validation_error
        for attempt in range(1, MAX_TRANSLATION_REPAIR_ATTEMPTS + 1):
            repair_context = build_translation_repair_context(
                chunk_context,
                current_payload,
                current_error,
                attempt=attempt,
            )
            try:
                result = translate_request(repair_context)
            except _WorkerStoppingError:
                raise
            except Exception as exc:
                error = f"第 {attempt} 次语义修订调用失败：{exc}"
                self._record_translation_exception(job_id, client, exc, error=error)
                raise RuntimeError(error) from exc

            try:
                validate_translation_result(repair_context, result.payload)
            except TranslationValidationError as repair_error:
                if (
                    repair_error.code not in REPAIRABLE_TRANSLATION_VALIDATION_CODES
                    or not repair_error.block_ids
                ):
                    error = f"第 {attempt} 次语义修订校验失败：{repair_error}"
                    self._record_translation_result(job_id, client, result, error=error)
                    raise RuntimeError(error) from repair_error

            try:
                candidate_payload = merge_translation_repair_payload(
                    current_payload, result.payload
                )
            except Exception as merge_error:
                error = f"第 {attempt} 次语义修订合并失败：{merge_error}"
                self._record_translation_result(job_id, client, result, error=error)
                raise RuntimeError(error) from merge_error
            try:
                validate_translation_result(chunk_context, candidate_payload)
            except TranslationValidationError as exc:
                error = f"第 {attempt} 次语义修订校验失败：{exc}"
                self._record_translation_result(job_id, client, result, error=error)
                if exc.code not in REPAIRABLE_TRANSLATION_VALIDATION_CODES or not exc.block_ids:
                    raise RuntimeError(error) from exc
                current_payload = candidate_payload
                current_error = exc
                continue

            return candidate_payload, result

        raise TranslationValidationError(
            f"模型语义修订 {MAX_TRANSLATION_REPAIR_ATTEMPTS} 次后仍未通过：{current_error}",
            code=current_error.code,
            block_ids=current_error.block_ids,
        )

    def _guard_translation_requests(self, client: ModelClient) -> _TranslateRequest:
        request_count = 0

        def translate(context: dict[str, object]) -> ModelResult:
            nonlocal request_count
            self._raise_if_stopping()
            if request_count >= CHUNK_COOLDOWN_EVERY_REQUESTS:
                if self.chunk_cooldown_seconds > 0 and bool(
                    self._cooldown_waiter(self.chunk_cooldown_seconds)
                ):
                    raise _WorkerStoppingError
                self._raise_if_stopping()
            request_count += 1
            return client.translate(context)

        return translate

    def _record_translation_result(
        self,
        job_id: str,
        client: ModelClient,
        result: ModelResult,
        *,
        error: str | None,
    ) -> None:
        self.storage.record_model_call(
            job_id=job_id,
            model=_qualified_model(client, result.model),
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            duration_ms=result.duration_ms,
            error=error,
            attempt_count=result.attempt_count,
            http_status=result.http_status,
            request_id=result.request_id,
        )

    def _record_translation_exception(
        self,
        job_id: str,
        client: ModelClient,
        exc: BaseException,
        *,
        error: str,
    ) -> None:
        attempts, duration_ms, http_status, request_id = _model_call_diagnostics(exc)
        self.storage.record_model_call(
            job_id=job_id,
            model=_qualified_model(client, client.model),
            input_tokens=0,
            output_tokens=0,
            duration_ms=duration_ms,
            error=error,
            attempt_count=attempts,
            http_status=http_status,
            request_id=request_id,
        )

    def _analyse_book(self, job_id: str, book_id: str, client: ModelClient) -> None:
        analysis_pack = build_book_analysis_pack(self.storage, book_id)
        ensure_book_analysis_capacity(
            analysis_pack,
            max_output_tokens=client.max_output_tokens,
            context_window_tokens=client.context_window_tokens,
        )
        result: ModelResult | None = None
        try:
            self._raise_if_stopping()
            result = client.analyse_book(analysis_pack)
            apply_book_analysis(
                self.storage,
                book_id,
                result.payload,
                source=f"{client.provider}:{result.model}",
                profile_version="analysis-v1",
            )
        except _WorkerStoppingError:
            raise
        except Exception as exc:
            attempts, duration_ms, http_status, request_id = _model_call_diagnostics(exc)
            self.storage.record_model_call(
                job_id=job_id,
                model=_qualified_model(
                    client, result.model if result is not None else client.model
                ),
                input_tokens=result.input_tokens if result is not None else 0,
                output_tokens=result.output_tokens if result is not None else 0,
                duration_ms=(result.duration_ms if result is not None else duration_ms),
                error=str(exc),
                attempt_count=(result.attempt_count if result is not None else attempts),
                http_status=http_status,
                request_id=(result.request_id if result is not None else request_id),
            )
            raise
        self.storage.record_model_call(
            job_id=job_id,
            model=_qualified_model(client, result.model),
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            duration_ms=result.duration_ms,
            error=None,
            attempt_count=result.attempt_count,
            http_status=result.http_status,
            request_id=result.request_id,
        )
        self.storage.finish_job(job_id)

    def _raise_if_stopping(self) -> None:
        if self._stop.is_set():
            raise _WorkerStoppingError

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                if not self._process_next_job_owned():
                    self._wake.wait(max(self.poll_seconds, self._cooldown_remaining()))
                    self._wake.clear()
        finally:
            self._release_ownership()

    def _cooldown_remaining(self) -> float:
        return max(0.0, self._cooldown_until - time.monotonic())


def _qualified_model(client: ModelClient, model: str) -> str:
    return f"{client.provider}:{model}"


def _translation_chunk_fingerprint(client: ModelClient, chunk_context: Mapping[str, object]) -> str:
    material = {
        "format_version": TRANSLATION_CHECKPOINT_FORMAT_VERSION,
        "pipeline_version": TRANSLATION_PROFILE_VERSION,
        "execution_identity": _client_execution_identity(client),
        "wire_chunk_context": chunk_context,
    }
    return hashlib.sha256(_canonical_json(material).encode("utf-8")).hexdigest()


def _client_execution_identity(client: ModelClient) -> dict[str, object]:
    identity: dict[str, object] = {
        "provider": client.provider,
        "model": client.model,
        "max_output_tokens": client.max_output_tokens,
        "context_window_tokens": client.context_window_tokens,
    }
    config = getattr(client, "config", None)
    if config is None:
        return identity
    for attribute in ("api_style", "reasoning_effort"):
        value = getattr(config, attribute, None)
        if isinstance(value, str):
            identity[attribute] = value
    base_url = getattr(config, "base_url", None)
    if isinstance(base_url, str):
        identity["base_url_sha256"] = hashlib.sha256(base_url.encode("utf-8")).hexdigest()
    return identity


def _alias_chunk_payload(
    stable_payload: Mapping[str, object], aliases: Mapping[str, str]
) -> dict[str, object]:
    """把已恢复的稳定 ID 临时映射回 wire ID，供缓存命中时重新校验。"""

    wire_payload = copy.deepcopy(dict(stable_payload))
    stable_to_alias = {stable_id: alias for alias, stable_id in aliases.items()}
    translations = wire_payload.get("translations")
    if not isinstance(translations, list):
        raise ValueError("检查点 translations 不是数组")
    for item in translations:
        if not isinstance(item, dict):
            raise ValueError("检查点翻译条目不是对象")
        stable_id = item.get("source_block_id")
        if not isinstance(stable_id, str) or stable_id not in stable_to_alias:
            raise ValueError("检查点包含当前分块之外的块 ID")
        item["source_block_id"] = stable_to_alias[stable_id]
    candidates = wire_payload.get("glossary_candidates")
    if isinstance(candidates, list):
        for item in candidates:
            if not isinstance(item, dict):
                raise ValueError("检查点术语候选不是对象")
            stable_id = item.get("evidence_block_id")
            if not isinstance(stable_id, str) or stable_id not in stable_to_alias:
                raise ValueError("检查点术语证据不属于当前分块")
            item["evidence_block_id"] = stable_to_alias[stable_id]
    return wire_payload


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _gateway_cooldown_seconds() -> float:
    raw = os.environ.get("YUSHU_GATEWAY_COOLDOWN_SECONDS", "30")
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("YUSHU_GATEWAY_COOLDOWN_SECONDS 必须是数字") from exc
    if value < 0:
        raise ValueError("YUSHU_GATEWAY_COOLDOWN_SECONDS 不能小于 0")
    return value


def _chunk_cooldown_seconds() -> float:
    raw = os.environ.get("YUSHU_CHUNK_COOLDOWN_SECONDS", "120")
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("YUSHU_CHUNK_COOLDOWN_SECONDS 必须是数字") from exc
    if value < 0:
        raise ValueError("YUSHU_CHUNK_COOLDOWN_SECONDS 不能小于 0")
    return value


def _model_call_error(exc: BaseException) -> ModelCallError | None:
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, ModelCallError):
            return current
        current = current.__cause__
    return None


def _retry_exhausted(exc: BaseException) -> bool:
    error = _model_call_error(exc)
    return error is not None and error.retry_exhausted


def _model_call_diagnostics(
    exc: BaseException,
) -> tuple[int, int, int | None, str | None]:
    error = _model_call_error(exc)
    if error is None:
        return (1, 0, None, None)
    return (
        error.attempt_count,
        error.duration_ms,
        error.http_status,
        error.request_id,
    )
