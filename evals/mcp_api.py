import asyncio
import json

import anthropic
from anthropic.lib.tools.mcp import mcp_content
from computer import MAX_TURNS, MODELS, cost, logged
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def call(session, block):
    result = await session.call_tool(block["name"], block["input"])
    return {"type": "tool_result", "tool_use_id": block["id"], "is_error": bool(result.is_error),
            "content": [mcp_content(part) for part in result.content]}


async def drive(server, model, prompt, transcript, budget_usd):
    client = anthropic.AsyncAnthropic()
    messages = [{"role": "user", "content": prompt}]
    spent, turns, answer = 0.0, 0, ""
    async with stdio_client(server) as streams, ClientSession(*streams) as session:
        instructions = (await session.initialize()).instructions
        tools = [{"name": tool.name, "description": tool.description, "input_schema": tool.input_schema}
                 for tool in (await session.list_tools()).tools]
        with transcript.open("w") as log:
            while turns < MAX_TURNS and spent < budget_usd:
                response = await client.messages.create(model=model, max_tokens=16000, system=instructions,
                                                        messages=messages, tools=tools,
                                                        cache_control={"type": "ephemeral"})
                turns += 1
                spent += cost(model, response.usage)
                content = [block.to_dict() for block in response.content]
                messages.append({"role": "assistant", "content": content})
                log.write(json.dumps({"type": "assistant", "message": {"content": [
                    dict(block, name=f"mcp__vnc__{block['name']}") if block["type"] == "tool_use" else block
                    for block in content]}}) + "\n")
                answer = "".join(block["text"] for block in content if block["type"] == "text") or answer
                results = [await call(session, block) for block in content if block["type"] == "tool_use"]
                if not results:
                    break
                messages.append({"role": "user", "content": results})
                log.write(json.dumps({"type": "user", "message": {
                    "content": [logged(result) for result in results]}}) + "\n")
            log.write(json.dumps({"type": "result", "total_cost_usd": round(spent, 4), "num_turns": turns,
                                  "result": answer}) + "\n")
    return 0 if turns < MAX_TURNS and spent < budget_usd else "budget"


def run(command, args, model_alias, prompt, transcript, budget_usd=2.0):
    server = StdioServerParameters(command=command, args=args)
    return asyncio.run(drive(server, MODELS[model_alias], prompt, transcript, budget_usd))
