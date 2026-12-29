# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
NVIDIA NIM Client for Warehouse Operations

Provides integration with NVIDIA NIM services for LLM and embedding operations.
"""

import logging
import httpx
import json
import asyncio
import hashlib
import math
from typing import TYPE_CHECKING, Dict, List, Optional, Any
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
import os
from dotenv import load_dotenv

if TYPE_CHECKING:
    from maiw_mcp.deadline import RequestDeadline

from maiw_mcp.deadline import RequestDeadlineExceeded
from maiw_models.deployment import default_resolver

load_dotenv()

logger = logging.getLogger(__name__)


def _getenv_int(key: str, default: int) -> int:
    """Safely get integer from environment variable, stripping comments."""
    value = os.getenv(key, str(default))
    # Strip comments (everything after #) and whitespace
    value = value.split("#")[0].strip()
    try:
        return int(value)
    except ValueError:
        logger.warning(
            f"Invalid integer value for {key}: '{value}', using default {default}"
        )
        return default


def _getenv_float(key: str, default: float) -> float:
    """Safely get float from environment variable, stripping comments."""
    value = os.getenv(key, str(default))
    # Strip comments (everything after #) and whitespace
    value = value.split("#")[0].strip()
    try:
        return float(value)
    except ValueError:
        logger.warning(
            f"Invalid float value for {key}: '{value}', using default {default}"
        )
        return default


def _getenv_bool(key: str, default: bool) -> bool:
    """Safely get boolean from environment variable, stripping comments."""
    value = os.getenv(key)
    if value is None:
        return default
    value = value.split("#")[0].strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    logger.warning(
        f"Invalid boolean value for {key}: '{value}', using default {default}"
    )
    return default


def _ensure_no_think_system_prompt(
    messages: List[Dict[str, str]],
) -> List[Dict[str, str]]:
    """Prepend /no_think to the first system message for Nemotron fast mode."""
    updated_messages = [dict(message) for message in messages]
    for message in updated_messages:
        if message.get("role") == "system":
            content = message.get("content") or ""
            if (
                "/no_think" not in content
                and "detailed thinking off" not in content.lower()
            ):
                message["content"] = f"/no_think\n{content}".strip()
            break
    else:
        updated_messages.insert(0, {"role": "system", "content": "/no_think"})
    return updated_messages


@dataclass
class NIMConfig:
    """NVIDIA NIM configuration.

    Deployment mode is controlled by MAIW_MODEL_PROVIDER:
      nvidia_hosted    (default) — NVIDIA public cloud (integrate.api.nvidia.com)
      local_nim                  — Self-hosted NIM; set MAIW_NIM_BASE_URL + MAIW_NIM_MODEL
      openai_compatible          — Any OpenAI-compatible endpoint
      enterprise                 — Enterprise NIM fleet; same env vars as local_nim

    MAIW_NIM_BASE_URL overrides LLM_NIM_URL when set.
    MAIW_NIM_MODEL overrides LLM_MODEL when set.
    MAIW_NIM_API_KEY overrides NVIDIA_API_KEY for the LLM endpoint when set.
    """

    llm_api_key: str = os.getenv("MAIW_NIM_API_KEY") or os.getenv("NVIDIA_API_KEY", "")
    llm_base_url: str = os.getenv("MAIW_NIM_BASE_URL") or os.getenv(
        "LLM_NIM_URL", "https://integrate.api.nvidia.com/v1"
    )
    embedding_api_key: str = os.getenv("EMBEDDING_API_KEY") or os.getenv(
        "NVIDIA_API_KEY", ""
    )
    embedding_base_url: str = os.getenv(
        "EMBEDDING_NIM_URL", "https://integrate.api.nvidia.com/v1"
    )
    llm_model: str = os.getenv("MAIW_NIM_MODEL") or os.getenv(
        "LLM_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b"
    )  # hosted Super retired 2026-10-19; ModelGateway passes the routed ID
    embedding_model: str = os.getenv("EMBEDDING_MODEL", "nvidia/nemotron-3-embed-1b")
    timeout: int = _getenv_int(
        "LLM_CLIENT_TIMEOUT", 240
    )  # 240s code default (doubled) to prevent premature timeouts
    # LLM generation parameters (configurable via environment variables)
    default_temperature: float = _getenv_float("LLM_TEMPERATURE", 0.1)
    default_max_tokens: int = _getenv_int("LLM_MAX_TOKENS", 2000)
    default_top_p: float = _getenv_float("LLM_TOP_P", 1.0)
    default_frequency_penalty: float = _getenv_float("LLM_FREQUENCY_PENALTY", 0.0)
    default_presence_penalty: float = _getenv_float("LLM_PRESENCE_PENALTY", 0.0)
    default_reasoning_budget: int = _getenv_int("LLM_REASONING_BUDGET", 0)
    default_enable_thinking: bool = _getenv_bool("LLM_ENABLE_THINKING", False)


def _extract_message_content(
    message: Dict[str, Any], allow_reasoning_fallback: bool = False
) -> str:
    """Extract assistant text from NIM chat completion message payloads."""
    content = message.get("content")
    if content:
        return content

    if not allow_reasoning_fallback:
        return ""

    reasoning_content = message.get("reasoning_content") or message.get("reasoning")
    if reasoning_content:
        return reasoning_content

    return ""


@dataclass
class LLMResponse:
    """LLM response structure."""

    content: str
    # usage may contain sub-objects (e.g. prompt_tokens_details) from newer
    # OpenAI-compatible NIM API versions — typed as Dict[str, Any] to accept them.
    usage: Dict[str, Any]
    model: str
    finish_reason: str
    # v2.0.1 round 2: the model identity exactly as the provider reported it
    # (``None`` when the provider response carried no ``model`` field).
    # ``model`` above keeps its legacy meaning (falls back to config); the
    # ModelGateway identity check uses ONLY this field.
    provider_model: Optional[str] = None


@dataclass
class EmbeddingResponse:
    """Embedding response structure."""

    embeddings: List[List[float]]
    # usage may contain sub-objects from newer NIM API versions.
    usage: Dict[str, Any]
    model: str


# v2.0.1 round 3: bump when the cache-key composition changes, so entries
# built under an older key format can never be served.
CACHE_KEY_VERSION = "v2.0.1-r3"


class NIMClient:
    """
    NVIDIA NIM client for LLM and embedding operations.

    Provides async access to NVIDIA's inference microservices for
    warehouse operational intelligence.
    """

    def __init__(
        self,
        config: Optional[NIMConfig] = None,
        enable_cache: bool = True,
        cache_ttl: int = 300,
    ):
        self.config = config or NIMConfig()
        self.enable_cache = enable_cache
        self.cache_ttl = cache_ttl  # Default 5 minutes
        self._response_cache: Dict[str, Dict[str, Any]] = {}
        self._cache_lock = asyncio.Lock()
        self._cache_stats = {"hits": 0, "misses": 0}

        # Validate configuration
        self._validate_config()

        self.llm_client = httpx.AsyncClient(
            base_url=self.config.llm_base_url,
            timeout=self.config.timeout,
            headers={
                "Authorization": f"Bearer {self.config.llm_api_key}",
                "Content-Type": "application/json",
            },
        )
        self.embedding_client = httpx.AsyncClient(
            base_url=self.config.embedding_base_url,
            timeout=self.config.timeout,
            headers={
                "Authorization": f"Bearer {self.config.embedding_api_key}",
                "Content-Type": "application/json",
            },
        )

    def _validate_config(self) -> None:
        """Validate NIM configuration and log warnings for common issues."""
        # Check for common misconfigurations
        if not self.config.llm_api_key or not self.config.llm_api_key.strip():
            logger.warning(
                "NVIDIA_API_KEY is not set or is empty. LLM requests will fail with authentication errors."
            )

        # Validate URL format using urlparse to avoid SonarQube warnings
        parsed_url = urlparse(self.config.llm_base_url)
        if parsed_url.scheme not in ("http", "https"):
            logger.error(
                f"Invalid LLM_NIM_URL format: {self.config.llm_base_url}\n"
                f"   URL must use http:// or https:// scheme"
            )

        # Security: HTTP protocol is only acceptable for localhost/development environments
        # For production deployments, HTTPS must be used to encrypt API communications
        # This check is acceptable for:
        # - localhost (127.0.0.1, 0.0.0.0) - development/testing only
        # - Internal network services in trusted environments
        # Production external services must use HTTPS
        if parsed_url.scheme == "http" and not (
            "localhost" in parsed_url.netloc
            or "127.0.0.1" in parsed_url.netloc
            or "0.0.0.0" in parsed_url.netloc
        ):
            logger.warning(
                "⚠️  SECURITY WARNING: LLM_NIM_URL uses HTTP protocol (insecure). "
                "Use HTTPS for production deployments to encrypt API communications. "
                "HTTP is only acceptable for localhost/development environments."
            )

        # Log configuration (without exposing API key)
        # Default: https://integrate.api.nvidia.com/v1 (NVIDIA public cloud)
        logger.info(
            f"NIM Client configured: base_url={self.config.llm_base_url}, "
            f"default_model={self.config.llm_model}, "
            f"api_key_set={bool(self.config.llm_api_key and self.config.llm_api_key.strip())}, "
            f"timeout={self.config.timeout}s"
        )

    def _generate_cache_key(
        self,
        messages: List[Dict[str, Any]],
        temperature: float,
        max_tokens: int,
        top_p: float,
        frequency_penalty: float,
        presence_penalty: float,
        model: Optional[str] = None,
        *,
        enable_thinking: Optional[bool] = None,
        reasoning_budget: Optional[int] = None,
        cache_scope: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Cache key over EVERYTHING that can change the answer (v2.0.1 round 3).

        Third re-audit N-2: the key ignored ``enable_thinking`` /
        ``reasoning_budget`` (a MEDIUM request was served HIGH's cached
        thinking-mode answer) and stripped timestamps, UUIDs and dates from the
        prompt (two different prompts shared one answer).  The key now covers:
        the exact messages (no normalisation), every sampling parameter, the
        dispatched physical model, the thinking mode and budget, and the
        caller's routing intent (``cache_scope``: reasoning level, risk level,
        modality, logical role, generation, deployment mode) plus a key-format
        version.  Requests that differ in any of these never share an entry.
        """
        cache_data = {
            "v": CACHE_KEY_VERSION,
            "messages": [
                {"role": m.get("role", "user"), "content": m.get("content")}
                for m in messages
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "top_p": top_p,
            "frequency_penalty": frequency_penalty,
            "presence_penalty": presence_penalty,
            "model": model or self.config.llm_model,
            "enable_thinking": enable_thinking,
            "reasoning_budget": reasoning_budget,
            "scope": cache_scope or {},
        }
        cache_string = json.dumps(cache_data, sort_keys=True, default=str)
        return hashlib.sha256(cache_string.encode()).hexdigest()

    async def _get_cached_response(self, cache_key: str) -> Optional[LLMResponse]:
        """Get cached response if available and not expired."""
        if not self.enable_cache:
            return None

        async with self._cache_lock:
            if cache_key not in self._response_cache:
                return None

            cached_item = self._response_cache[cache_key]
            expires_at = cached_item.get("expires_at")

            # Check if expired
            if expires_at and datetime.now(timezone.utc) > expires_at:
                del self._response_cache[cache_key]
                logger.debug(f"Cache entry expired for key: {cache_key[:16]}...")
                return None

            self._cache_stats["hits"] += 1
            logger.info(f"✅ Cache hit for LLM request (key: {cache_key[:16]}...)")
            return cached_item.get("response")

    async def _cache_response(self, cache_key: str, response: LLMResponse) -> None:
        """Cache LLM response."""
        if not self.enable_cache:
            return

        async with self._cache_lock:
            now = datetime.now(timezone.utc)
            expires_at = now + timedelta(seconds=self.cache_ttl)

            self._response_cache[cache_key] = {
                "response": response,
                "expires_at": expires_at,
                "cached_at": now,
            }

            logger.debug(
                f"Cached LLM response (key: {cache_key[:16]}..., TTL: {self.cache_ttl}s)"
            )

    async def clear_cache(self) -> None:
        """Clear all cached responses."""
        async with self._cache_lock:
            self._response_cache.clear()
            logger.info("LLM response cache cleared")

    def get_cache_stats(self) -> Dict[str, Any]:
        """Get cache statistics."""
        total_requests = self._cache_stats["hits"] + self._cache_stats["misses"]
        hit_rate = (
            (self._cache_stats["hits"] / total_requests * 100)
            if total_requests > 0
            else 0
        )

        return {
            "hits": self._cache_stats["hits"],
            "misses": self._cache_stats["misses"],
            "total_requests": total_requests,
            "hit_rate_percent": round(hit_rate, 2),
            "cached_entries": len(self._response_cache),
            "cache_enabled": self.enable_cache,
        }

    async def close(self):
        """Close HTTP clients."""
        await self.llm_client.aclose()
        await self.embedding_client.aclose()

    async def generate_response(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        top_p: Optional[float] = None,
        frequency_penalty: Optional[float] = None,
        presence_penalty: Optional[float] = None,
        stream: bool = False,
        max_retries: int = 3,
        reasoning_budget: Optional[int] = None,
        enable_thinking: Optional[bool] = None,
        model_override: Optional[str] = None,
        deadline: Optional["RequestDeadline"] = None,
        cache_scope: Optional[Dict[str, Any]] = None,
    ) -> LLMResponse:
        """
        Generate response using NVIDIA NIM LLM with retry logic.

        Args:
            messages: List of message dictionaries with 'role' and 'content'
            temperature: Sampling temperature (0.0 to 2.0). If None, uses config default.
            max_tokens: Maximum tokens to generate. If None, uses config default.
            top_p: Nucleus sampling parameter (0.0 to 1.0). If None, uses config default.
            frequency_penalty: Frequency penalty (-2.0 to 2.0). If None, uses config default.
            presence_penalty: Presence penalty (-2.0 to 2.0). If None, uses config default.
            stream: Whether to stream the response
            max_retries: Maximum number of retry attempts

        Returns:
            LLMResponse with generated content
        """
        # Use config defaults if parameters are not provided
        temperature = (
            temperature if temperature is not None else self.config.default_temperature
        )
        max_tokens = (
            max_tokens if max_tokens is not None else self.config.default_max_tokens
        )
        top_p = top_p if top_p is not None else self.config.default_top_p
        frequency_penalty = (
            frequency_penalty
            if frequency_penalty is not None
            else self.config.default_frequency_penalty
        )
        presence_penalty = (
            presence_penalty
            if presence_penalty is not None
            else self.config.default_presence_penalty
        )

        effective_model = model_override or self.config.llm_model
        resolved_enable_thinking = (
            self.config.default_enable_thinking
            if enable_thinking is None
            else enable_thinking
        )
        is_nemotron = "nemotron" in effective_model.lower()
        effective_budget: Optional[int] = None
        if is_nemotron and resolved_enable_thinking:
            effective_budget = (
                self.config.default_reasoning_budget
                if reasoning_budget is None
                else reasoning_budget
            )

        # Check cache first (skip for streaming).  Round 3: the key includes the
        # thinking mode/budget and the caller's routing intent (cache_scope).
        cache_key: Optional[str] = None
        if not stream and self.enable_cache:
            cache_key = self._generate_cache_key(
                messages,
                temperature,
                max_tokens,
                top_p,
                frequency_penalty,
                presence_penalty,
                model=effective_model,
                enable_thinking=bool(resolved_enable_thinking),
                reasoning_budget=effective_budget,
                cache_scope=cache_scope,
            )
            cached_response = await self._get_cached_response(cache_key)
            if cached_response:
                return cached_response
            else:
                self._cache_stats["misses"] += 1

        request_messages = messages
        if "nemotron" in effective_model.lower() and not resolved_enable_thinking:
            request_messages = _ensure_no_think_system_prompt(messages)

        payload = {
            "model": effective_model,
            "messages": request_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }

        # Add optional parameters if they differ from defaults
        # Use math.isclose() for floating point comparisons to avoid precision issues
        if not math.isclose(top_p, 1.0, rel_tol=1e-09, abs_tol=1e-09):
            payload["top_p"] = top_p
        if not math.isclose(frequency_penalty, 0.0, abs_tol=1e-09):
            payload["frequency_penalty"] = frequency_penalty
        if not math.isclose(presence_penalty, 0.0, abs_tol=1e-09):
            payload["presence_penalty"] = presence_penalty

        if is_nemotron:
            # Thinking is switched explicitly both ways.  A token budget is sent
            # only when one is configured (> 0): hosted Nemotron 3 Ultra rejects
            # any ``reasoning_budget`` with HTTP 400 ("thinking_token_budget is
            # not yet supported by the V2 model runner"), so the default (0)
            # must not put the field on the wire.
            payload["chat_template_kwargs"] = {
                "enable_thinking": bool(resolved_enable_thinking)
            }
            if resolved_enable_thinking and effective_budget:
                payload["reasoning_budget"] = effective_budget

        last_exception = None

        for attempt in range(max_retries):
            # ── Deadline budget check before this attempt ──────────────────────
            attempt_timeout: Optional[float] = None
            if deadline is not None:
                try:
                    attempt_timeout = deadline.effective_timeout(self.config.timeout)
                except RequestDeadlineExceeded:
                    logger.warning(
                        "retry_suppressed_deadline: deadline expired before "
                        "LLM attempt %d/%d",
                        attempt + 1,
                        max_retries,
                    )
                    raise

            try:
                logger.info(f"LLM generation attempt {attempt + 1}/{max_retries}")
                post_kwargs: Dict[str, Any] = {"json": payload}
                if attempt_timeout is not None:
                    post_kwargs["timeout"] = attempt_timeout
                response = await self.llm_client.post(
                    "/chat/completions", **post_kwargs
                )
                response.raise_for_status()

                data = response.json()
                message = data["choices"][0]["message"]

                reported_model = data.get("model")
                llm_response = LLMResponse(
                    content=_extract_message_content(message),
                    usage=data.get("usage", {}),
                    model=data.get("model", self.config.llm_model),
                    finish_reason=data["choices"][0].get("finish_reason", "stop"),
                    # Round 3: only a non-empty string is an identity; a
                    # missing / empty / non-string value stays None and the
                    # gateway fails closed (MODEL_IDENTITY_UNVERIFIABLE).
                    provider_model=(
                        reported_model
                        if isinstance(reported_model, str) and reported_model.strip()
                        else None
                    ),
                )

                # Cache the response (skip for streaming) under the same key —
                # v2.0.1 round 4 (fourth re-audit NEW4-P2-04): ONLY after the
                # provider-reported identity matched the dispatched model
                # exactly, or exactly an identity the approved table lists for
                # it (the same rule ModelGateway enforces).  A missing,
                # malformed or mismatched identity is returned to the caller
                # (which fails closed) but never cached, so a fixed provider is
                # called afresh instead of replaying a stale failure / an
                # unverified answer for the TTL.
                if cache_key is not None:
                    if default_resolver().accepts_reported_identity(
                        effective_model, llm_response.provider_model
                    ):
                        await self._cache_response(cache_key, llm_response)
                    else:
                        logger.warning(
                            "LLM response not cached: provider-reported model "
                            "identity does not match the dispatched model"
                        )

                return llm_response

            except (httpx.TimeoutException, asyncio.TimeoutError) as e:
                last_exception = e
                logger.error(
                    f"⏱️ LLM TIMEOUT: Generation attempt {attempt + 1}/{max_retries} timed out after "
                    f"{(attempt_timeout if attempt_timeout is not None else self.config.timeout):.1f}s | "
                    f"Model: {effective_model} | "
                    f"Max tokens: {max_tokens} | "
                    f"Temperature: {temperature}"
                )
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    if deadline is not None:
                        remaining = deadline.remaining_seconds
                        if remaining <= wait_time:
                            logger.warning(
                                "retry_suppressed_deadline: %.3fs remaining < %ss "
                                "backoff after timeout on attempt %d",
                                remaining,
                                wait_time,
                                attempt + 1,
                            )
                            raise
                    logger.info(f"Retrying in {wait_time} seconds...")
                    await asyncio.sleep(wait_time)
                else:
                    logger.error(
                        f"LLM generation failed after {max_retries} attempts due to timeout: {e}"
                    )
                    raise
            except httpx.HTTPStatusError as e:
                last_exception = e
                status_code = e.response.status_code
                error_detail = str(e)

                # Log detailed error information
                logger.warning(
                    f"LLM generation attempt {attempt + 1} failed: HTTP {status_code} - {error_detail}"
                )

                # Don't retry on client errors (4xx) except 429 (rate limit)
                if status_code == 404:
                    logger.error(
                        f"LLM endpoint not found (404). Check LLM_NIM_URL configuration. "
                        f"Current URL: {self.config.llm_base_url}"
                    )
                    # Don't retry 404 errors - configuration issue
                    raise ConnectionError(
                        "LLM service endpoint not found. Please check the LLM service configuration."
                    ) from e
                elif status_code == 401 or status_code == 403:
                    logger.error(
                        f"LLM authentication failed ({status_code}). Check NVIDIA_API_KEY configuration."
                    )
                    # Don't retry auth errors
                    raise ConnectionError(
                        "LLM service authentication failed. Please check API key configuration."
                    ) from e
                elif status_code == 429:
                    # Rate limit - retry with backoff
                    if attempt < max_retries - 1:
                        wait_time = 2**attempt
                        if deadline is not None:
                            remaining = deadline.remaining_seconds
                            if remaining <= wait_time:
                                logger.warning(
                                    "retry_suppressed_deadline: %.3fs remaining < %ss "
                                    "backoff after 429 on attempt %d",
                                    remaining,
                                    wait_time,
                                    attempt + 1,
                                )
                                raise ConnectionError(
                                    "LLM service is currently rate-limited. Please try again in a moment."
                                ) from e
                        logger.info(f"Rate limited. Retrying in {wait_time} seconds...")
                        await asyncio.sleep(wait_time)
                    else:
                        logger.error(
                            f"LLM generation failed after {max_retries} attempts due to rate limiting"
                        )
                        raise ConnectionError(
                            "LLM service is currently rate-limited. Please try again in a moment."
                        ) from e
                elif 400 <= status_code < 500:
                    # Other client errors - don't retry
                    logger.error(f"LLM client error ({status_code}): {error_detail}")
                    raise ConnectionError(
                        "LLM service request failed. Please check your request and try again."
                    ) from e
                else:
                    # Server errors (5xx) - retry
                    if attempt < max_retries - 1:
                        wait_time = 2**attempt
                        if deadline is not None:
                            remaining = deadline.remaining_seconds
                            if remaining <= wait_time:
                                logger.warning(
                                    "retry_suppressed_deadline: %.3fs remaining < %ss "
                                    "backoff after HTTP %d on attempt %d",
                                    remaining,
                                    wait_time,
                                    status_code,
                                    attempt + 1,
                                )
                                raise ConnectionError(
                                    "LLM service is temporarily unavailable. Please try again later."
                                ) from e
                        logger.info(
                            f"Server error ({status_code}). Retrying in {wait_time} seconds..."
                        )
                        await asyncio.sleep(wait_time)
                    else:
                        logger.error(
                            f"LLM generation failed after {max_retries} attempts: {error_detail}"
                        )
                        raise ConnectionError(
                            "LLM service is temporarily unavailable. Please try again later."
                        ) from e
            except httpx.RequestError as e:
                last_exception = e
                logger.warning(
                    f"LLM generation attempt {attempt + 1} failed: Request error - {e}"
                )
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    if deadline is not None:
                        remaining = deadline.remaining_seconds
                        if remaining <= wait_time:
                            logger.warning(
                                "retry_suppressed_deadline: %.3fs remaining < %ss "
                                "backoff after request error on attempt %d",
                                remaining,
                                wait_time,
                                attempt + 1,
                            )
                            raise ConnectionError(
                                "Unable to connect to LLM service. Please check your network connection and service configuration."
                            ) from e
                    logger.info(f"Retrying in {wait_time} seconds...")
                    await asyncio.sleep(wait_time)
                else:
                    logger.error(
                        f"LLM generation failed after {max_retries} attempts: {e}"
                    )
                    raise ConnectionError(
                        "Unable to connect to LLM service. Please check your network connection and service configuration."
                    ) from e
            except RequestDeadlineExceeded:
                raise  # must not be swallowed by the generic handler
            except Exception as e:
                last_exception = e
                logger.warning(f"LLM generation attempt {attempt + 1} failed: {e}")
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    if deadline is not None:
                        remaining = deadline.remaining_seconds
                        if remaining <= wait_time:
                            logger.warning(
                                "retry_suppressed_deadline: %.3fs remaining < %ss "
                                "backoff after error on attempt %d",
                                remaining,
                                wait_time,
                                attempt + 1,
                            )
                            raise ConnectionError(
                                "LLM service error occurred. Please try again or contact support if the issue persists."
                            ) from e
                    logger.info(f"Retrying in {wait_time} seconds...")
                    await asyncio.sleep(wait_time)
                else:
                    logger.error(
                        f"LLM generation failed after {max_retries} attempts: {e}"
                    )
                    raise ConnectionError(
                        "LLM service error occurred. Please try again or contact support if the issue persists."
                    ) from e

    async def generate_embeddings(
        self, texts: List[str], model: Optional[str] = None, input_type: str = "query"
    ) -> EmbeddingResponse:
        """
        Generate embeddings using NVIDIA NIM embedding service.

        Args:
            texts: List of texts to embed
            model: Embedding model to use (optional)
            input_type: Type of input ("query" or "passage")

        Returns:
            EmbeddingResponse with embeddings
        """
        try:
            payload = {
                "model": model or self.config.embedding_model,
                "input": texts,
                "input_type": input_type,
            }

            response = await self.embedding_client.post("/embeddings", json=payload)
            response.raise_for_status()

            data = response.json()

            return EmbeddingResponse(
                embeddings=[item["embedding"] for item in data["data"]],
                usage=data.get("usage", {}),
                model=data.get("model", self.config.embedding_model),
            )

        except Exception as e:
            logger.error(f"Embedding generation failed: {e}")
            raise

    async def health_check(self) -> Dict[str, bool]:
        """
        Check health of NVIDIA NIM services.

        Returns:
            Dictionary with service health status
        """
        try:
            # Test LLM service
            llm_healthy = False
            try:
                test_response = await self.generate_response(
                    [{"role": "user", "content": "Hello"}], max_tokens=10
                )
                llm_healthy = bool(test_response.content)
            except Exception:
                pass

            # Test embedding service
            embedding_healthy = False
            try:
                test_embeddings = await self.generate_embeddings(["test"])
                embedding_healthy = bool(test_embeddings.embeddings)
            except Exception:
                pass

            return {
                "llm_service": llm_healthy,
                "embedding_service": embedding_healthy,
                "overall": llm_healthy and embedding_healthy,
            }

        except Exception as e:
            logger.error(f"Health check failed: {e}")
            return {"llm_service": False, "embedding_service": False, "overall": False}


# Global NIM client instance
_nim_client: Optional[NIMClient] = None


async def get_nim_client(enable_cache: bool = True, cache_ttl: int = 300) -> NIMClient:
    """Get or create the global NIM client instance."""
    global _nim_client
    if _nim_client is None:
        # Enable caching by default for better performance
        cache_enabled = os.getenv("LLM_CACHE_ENABLED", "true").lower() == "true"
        cache_ttl_seconds = _getenv_int("LLM_CACHE_TTL_SECONDS", cache_ttl)
        _nim_client = NIMClient(
            enable_cache=cache_enabled and enable_cache, cache_ttl=cache_ttl_seconds
        )
        logger.info(
            f"NIM Client initialized with caching: {cache_enabled and enable_cache} (TTL: {cache_ttl_seconds}s)"
        )
    return _nim_client


async def close_nim_client() -> None:
    """Close the global NIM client instance."""
    global _nim_client
    if _nim_client:
        await _nim_client.close()
        _nim_client = None
