from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


urlopen = build_opener(_RejectRedirect()).open


class ModelRequestError(RuntimeError):
    pass


def stream_chat_completion(
    *,
    url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    temperature: float,
    max_tokens: int,
    thinking: bool | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield provider chunks immediately; never treat a truncated stream as success."""
    body: dict[str, Any] = {
        "model": model, "messages": messages, "temperature": temperature,
        "max_tokens": max_tokens, "stream": True,
    }
    if tools:
        body.update(tools=tools, tool_choice="auto")
    if thinking is not None:
        body["thinking"] = {"type": "enabled" if thinking else "disabled"}
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = Request(
        url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST",
    )
    try:
        with urlopen(request, timeout=90) as response:  # noqa: S310 - validated URL
            data: list[str] = []
            for raw_line in response:
                line = raw_line.decode("utf-8").rstrip("\r\n")
                if line.startswith("data:"):
                    data.append(line[5:].lstrip(" "))
                elif not line and data:
                    event = "\n".join(data)
                    data.clear()
                    if event == "[DONE]":
                        return
                    chunk = json.loads(event)
                    if not isinstance(chunk, dict) or "error" in chunk:
                        raise ModelRequestError("模型流返回了错误或无效数据")
                    yield chunk
            raise ModelRequestError("模型输出意外中断，请重试")
    except HTTPError as exc:
        raise ModelRequestError(f"模型服务返回 {exc.code}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ModelRequestError("模型流连接失败或数据格式无效") from exc


DEFAULT_ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta/openai",
    "deepseek": "https://api.deepseek.com",
    "moonshot": "https://api.moonshot.cn/v1",
    "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "zhipu": "https://open.bigmodel.cn/api/paas/v4",
    "minimax": "https://api.minimax.chat/v1",
    "yi": "https://api.lingyiwanwu.com/v1",
    "stepfun": "https://api.stepfun.com/v1",
    "ollama": "http://localhost:11434/v1",
    "groq": "https://api.groq.com/openai/v1",
    "perplexity": "https://api.perplexity.ai",
    "mistral": "https://api.mistral.ai/v1",
}


def normalize_provider_endpoint(provider: str, endpoint: str) -> str:
    endpoint = endpoint.strip().rstrip("/")
    if provider == "deepseek" and endpoint == "https://api.deepseek.com/v1":
        return DEFAULT_ENDPOINTS["deepseek"]
    return endpoint


def resolve_api_url(provider: str, custom_endpoint: str | None, resource: str) -> str:
    if provider in {"anthropic", "azure"}:
        raise ModelRequestError(f"当前版本暂不支持 {provider} 的专用协议")
    endpoint = normalize_provider_endpoint(
        provider, custom_endpoint or DEFAULT_ENDPOINTS.get(provider, "")
    )
    if not endpoint:
        raise ModelRequestError(f"没有配置 {provider} 的接口地址")
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ModelRequestError("模型接口地址无效")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ModelRequestError("远程模型接口必须使用 HTTPS")
    if endpoint.endswith(f"/{resource}"):
        return endpoint
    return f"{endpoint}/{resource}"


def resolve_chat_url(provider: str, custom_endpoint: str | None) -> str:
    return resolve_api_url(provider, custom_endpoint, "chat/completions")


def check_model_connection(url: str, api_key: str) -> None:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=20) as response:  # noqa: S310 - validated URL
            if response.status >= 400:
                raise ModelRequestError(f"模型服务返回 {response.status}")
    except HTTPError as exc:
        raise ModelRequestError(f"模型服务返回 {exc.code}") from exc
    except (URLError, TimeoutError) as exc:
        raise ModelRequestError("暂时无法连接模型服务") from exc


def request_chat_completion(
    *,
    url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    temperature: float,
    max_tokens: int,
    thinking: bool | None = None,
    json_output: bool = False,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if thinking is not None:
        body["thinking"] = {"type": "enabled" if thinking else "disabled"}
    if json_output:
        body["response_format"] = {"type": "json_object"}
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = Request(url, data=payload, headers=headers, method="POST")
    try:
        with urlopen(request, timeout=90) as response:  # noqa: S310 - validated URL
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        exc.close()
        if exc.code in {401, 403}:
            raise ModelRequestError("模型服务认证失败，请检查 API Key") from exc
        raise ModelRequestError(f"模型服务返回 {exc.code}") from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ModelRequestError("暂时无法连接模型服务") from exc
    if not isinstance(result, dict):
        raise ModelRequestError("模型服务返回了无法识别的数据")
    return result
