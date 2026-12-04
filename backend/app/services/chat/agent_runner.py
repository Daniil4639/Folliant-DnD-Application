"""Provider-neutral bounded tool loop. No HTTP/SSE or concrete tool names."""
import asyncio
import hashlib
import json
from contextlib import aclosing
from types import SimpleNamespace
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import InMemorySaver
from backend.app.llm.schemas import GenerationRequest, Message, ToolCall, ToolDefinition, ProviderError
from backend.app.mcp_client.models import RuntimeFailure
from backend.app.services.chat.chat_context import record_input_usage


class RunState(TypedDict):
    request: dict
    transcript: list[dict]
    protected: int
    prefix: int
    step: int
    pending: list[dict]
    tool_fingerprints: dict[str, str]
    call_index: int
    done: bool
    text: str


def bounded(value, limit=24000):
    raw = json.dumps(value, ensure_ascii=False, default=str)
    encoded = raw.encode("utf-8")
    if len(encoded) <= limit:
        return raw

    def shortened(size):
        preview = encoded[:size].decode("utf-8", errors="ignore")
        return json.dumps({"truncated": True, "notice": "Result shortened; request narrower data.",
                           "preview": preview}, ensure_ascii=False)

    smallest = shortened(0)
    if len(smallest.encode("utf-8")) > limit:
        raise ValueError("Result limit is too small for the truncation notice")
    best, low, high = smallest, 0, min(len(encoded), limit)
    while low <= high:
        middle = (low + high) // 2
        candidate = shortened(middle)
        if len(candidate.encode("utf-8")) <= limit:
            best, low = candidate, middle + 1
        else:
            high = middle - 1
    return best


class AgentRunner:
    def __init__(self, manager, executor, store, builder, max_steps=8, trusted_read_servers=(), checkpointer=None):
        self.manager, self.executor, self.store, self.builder = manager, executor, store, builder
        self.max_steps, self.trusted_read_servers = max_steps, set(trusted_read_servers)
        self.checkpointer = checkpointer or InMemorySaver()

    def approval_required(self, tool):
        hints = tool.annotations or {}
        return not (tool.server_id in self.trusted_read_servers and hints.get("readOnlyHint") is True
                    and hints.get("destructiveHint") is not True)

    async def discover(self, server_ids):
        tools = {}
        for server_id in dict.fromkeys(server_ids):
            try:
                await self.manager.connect(server_id)
                await self.manager.refresh_tools(server_id)
            except (RuntimeFailure, KeyError):
                continue
            for tool in self.manager.registry.list(server_id):
                if tool.available:
                    alias = "mcp_" + hashlib.sha256(tool.id.encode()).hexdigest()[:40]
                    tools[alias] = tool
        return tools

    def fit(self, request, protected_start, protected_prefix=1):
        budget = request.context_window_tokens - request.selection.max_output_tokens - 256

        def size():
            return sum(self.builder.counter.count(m) for m in request.messages) + len(
                json.dumps([t.model_dump() for t in request.tools], ensure_ascii=False).encode())

        # Drop oldest whole user exchanges, never active call/result groups.
        while size() > budget and protected_start > protected_prefix:
            end = next((i for i in range(protected_prefix + 1, protected_start) if request.messages[i].role == "user"),
                       protected_start)
            del request.messages[protected_prefix:end]
            protected_start -= end - protected_prefix
        if size() > budget:
            raise ProviderError("invalid_request",
                                "Инструкции, инструменты и текущий обмен не помещаются в контекст. Увеличьте окно или подключите меньше MCP.")
        return protected_start

    async def _reject_call(self, run_id, call, tool, result):
        """Record calls that cannot be sent to MCP, including unknown tool names."""
        identity = tool or SimpleNamespace(server_id="", name=call.name[:255])
        row = await self.store.create(run_id, call.id, identity,
                                      {"invalid_arguments_preview": call.arguments_json[:1000]}, False)
        await self.store.finish(row["id"], "failed", result)
        return result

    async def _execute_call(self, run_id, call, tools, state):
        existing = await self.store.by_call(run_id, call.id)
        if existing and existing["status"] in ("completed", "failed", "denied") and existing["result"] is not None:
            return existing["result"]
        if existing and existing["status"] in ("running", "unknown", "interrupted", "cancelled"):
            raise ProviderError("unknown_outcome", "Результат прежнего MCP-вызова неизвестен. Проверьте данные перед повтором.")
        tool = tools.get(call.name)
        if tool is None:
            return await self._reject_call(run_id, call, None, {"status": "unknown_tool"})
        try:
            if len(call.arguments_json.encode()) > 32000:
                raise ValueError("Tool arguments exceed the limit")
            args = call.arguments()
        except (ValueError, TypeError):
            return await self._reject_call(run_id, call, tool,
                                           {"status": "invalid_arguments", "message": "Expected a bounded JSON object"})

        approval = self.approval_required(tool)
        row = await self.store.create(run_id, call.id, tool, args, approval)
        if row["status"] in ("completed", "failed", "denied") and row["result"] is not None:
            return row["result"]
        if row["status"] in ("running", "unknown", "interrupted", "cancelled"):
            raise ProviderError("unknown_outcome", "Результат прежнего MCP-вызова неизвестен. Проверьте данные перед повтором.")
        sent = False
        try:
            if approval:
                state["phase"] = "waiting_approval"
                await self.store.phase(run_id, "waiting_approval")
                while (await self.store.get(row["id"]))["status"] == "waiting_approval":
                    await asyncio.sleep(.25)

            decision = await self.store.get(row["id"])
            if decision["status"] == "denied":
                result = {"status": "permission_denied",
                          "message": "User rejected this action; do not retry it."}
                await self.store.finish(row["id"], "denied", result)
                return result

            if self.manager.registry.get(tool.id) != tool:
                raise ProviderError("conflict", "Описание инструмента изменилось. Запросите действие заново.")
            state["phase"] = "tool_running"
            await self.store.phase(run_id, "tool_running")
            await self.store.finish(row["id"], "running")
            sent = True
            result = (await self.executor.execute(tool.id, args)).model_dump(mode="json")
            uncertain = result["status"] in ("connection_error", "timeout", "protocol_error")
            audit_status = "unknown" if uncertain else "completed" if result["status"] == "success" else "failed"
            await self.store.finish(row["id"], audit_status, json.loads(bounded(result, 64000)))
            if uncertain:
                raise ProviderError("unknown_outcome",
                                    "Результат MCP-операции неизвестен. Проверьте данные перед повтором.")
            return result
        except asyncio.CancelledError:
            if sent:
                await self.store.finish(row["id"], "unknown",
                                        {"message": "Operation may have reached the server; verify before retrying."})
            raise
        except Exception:
            current = await self.store.get(row["id"])
            if current["status"] in ("approved", "running", "waiting_approval"):
                await self.store.finish(row["id"], "unknown" if sent else "failed")
            raise

    def _graph(self, run_id, settings, provider, progress):
        async def generate(saved: RunState):
            if saved["step"] >= self.max_steps:
                raise ProviderError("step_limit", "Достигнут лимит шагов агента. Выполненные операции сохранены; автоматического повтора нет.")
            request = GenerationRequest.model_validate(saved["request"])
            tools = await self.discover(settings.get("mcp_servers", []))
            if saved["step"] == 0:
                request.tools = [ToolDefinition(name=alias, description=t.description or "", parameters=t.input_schema)
                                 for alias, t in tools.items()]
            fingerprints = {alias: hashlib.sha256(json.dumps(
                tool.model_dump(mode="json"), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                            for alias, tool in tools.items() if any(item.name == alias for item in request.tools)}
            progress["tool_schema_bytes"] = len(json.dumps(
                [t.model_dump() for t in request.tools], ensure_ascii=False).encode())
            previous_text = saved["text"]
            progress["text"] = previous_text
            protected = self.fit(request, saved["protected"], saved["prefix"])
            progress["phase"] = "generating"
            await self.store.phase(run_id, "generating")
            response = None

            async def stream_once():
                nonlocal response
                async with aclosing(provider.stream(request)) as stream:
                    async for event in stream:
                        if event.type == "text_delta":
                            progress["text"] += event.text or ""
                        elif event.type == "completed":
                            response = event.response

            try:
                await stream_once()
            except ProviderError as exc:
                if exc.code != "unsupported" or saved["step"] or not request.tools:
                    raise
                request.tools = []
                progress["text"] = previous_text
                await stream_once()
            if response is None:
                raise ProviderError("protocol_error", "Поток завершился без итогового ответа")
            record_input_usage(progress, response, request, self.builder.counter)
            message = response.message
            progress["text"] = previous_text + message.text
            if message.tool_calls and response.finish_reason not in ("tool_calls", "stop"):
                raise ProviderError("protocol_error", "Неполный ответ с вызовами инструментов: выполнение остановлено")
            if len(message.tool_calls) > 16:
                raise ProviderError("invalid_request", "Слишком много вызовов за один шаг")
            transcript = [*saved["transcript"], message.model_dump(mode="json")]
            request.messages.append(message)
            if not message.tool_calls:
                await self.store.transcript(run_id, [Message.model_validate(m) for m in transcript])
                if response.finish_reason == "length":
                    progress["error"] = "Ответ достиг лимита токенов"
            return {"request": request.model_dump(mode="json"), "transcript": transcript,
                    "protected": protected, "step": saved["step"] + 1,
                    "pending": [c.model_dump(mode="json") for c in message.tool_calls],
                    "tool_fingerprints": fingerprints,
                    "call_index": 0, "done": not message.tool_calls, "text": progress["text"]}

        async def execute(saved: RunState):
            call = ToolCall.model_validate(saved["pending"][saved["call_index"]])
            tools = await self.discover(settings.get("mcp_servers", []))
            tool = tools.get(call.name)
            existing = await self.store.by_call(run_id, call.id)
            if existing and existing["status"] in ("running", "unknown", "interrupted", "cancelled"):
                raise ProviderError("unknown_outcome", "Результат прежнего MCP-вызова неизвестен. Проверьте данные перед повтором.")
            if existing is None or existing["status"] not in ("completed", "failed", "denied"):
                fingerprint = hashlib.sha256(json.dumps(
                    tool.model_dump(mode="json"), sort_keys=True, ensure_ascii=False).encode()).hexdigest() if tool else None
                if saved["tool_fingerprints"].get(call.name) != fingerprint and call.name in saved["tool_fingerprints"]:
                    if existing:
                        await self.store.finish(existing["id"], "failed", {"status": "tool_changed"})
                    raise ProviderError("conflict", "Описание MCP-инструмента изменилось. Вызов не выполнен.")
            result = await self._execute_call(run_id, call, tools, progress)
            request = GenerationRequest.model_validate(saved["request"])
            result_message = Message(role="tool", tool_call_id=call.id,
                                     text=bounded(result, min(12000, max(512, (
                                         request.context_window_tokens - request.selection.max_output_tokens) // 4))))
            request.messages.append(result_message)
            transcript = [*saved["transcript"], result_message.model_dump(mode="json")]
            await self.store.transcript(run_id, [Message.model_validate(m) for m in transcript])
            next_index = saved["call_index"] + 1
            text = saved["text"] + ("\n\n" if next_index == len(saved["pending"]) and saved["text"] else "")
            progress["text"] = text
            return {"request": request.model_dump(mode="json"), "transcript": transcript,
                    "call_index": next_index, "text": text}

        graph = StateGraph(RunState)
        graph.add_node("generate", generate)
        graph.add_node("execute", execute)
        graph.add_edge(START, "generate")
        graph.add_conditional_edges("generate", lambda s: END if s["done"] else "execute")
        graph.add_conditional_edges("execute", lambda s: "generate" if s["call_index"] == len(s["pending"]) else "execute")
        return graph.compile(checkpointer=self.checkpointer)

    async def run(self, run_id, settings, request, provider, state, resume=False):
        graph = self._graph(run_id, settings, provider, state)
        initial = None if resume else {"request": request.model_dump(mode="json"), "transcript": [],
                                      "protected": len(request.messages) - 1,
                                      "prefix": settings.get("_context_prefix", 1), "step": 0, "pending": [],
                                      "tool_fingerprints": {}, "call_index": 0, "done": False, "text": ""}
        result = await graph.ainvoke(initial, {"configurable": {"thread_id": run_id}}, durability="sync")
        state["text"] = result["text"]
