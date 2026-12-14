import base64
import io
import json
import subprocess
import time

import anthropic
from PIL import Image

MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}
SCALE = 2
MAX_TURNS = 60
NOT_EXECUTED = "Not executed: an earlier computer action in this turn failed."
BUTTONS = {"left_click": (1, 1), "right_click": (3, 1), "middle_click": (2, 1), "double_click": (1, 2),
           "triple_click": (1, 3)}
WHEEL = {"up": 4, "down": 5, "left": 6, "right": 7}


class Desktop:
    def __init__(self, container):
        self.container = container

    def run(self, *args):
        cmd = ["docker", "exec", "-e", "DISPLAY=:0", self.container, *args]
        return subprocess.run(cmd, capture_output=True, check=True, timeout=60).stdout

    def xdotool(self, *args):
        return self.run("xdotool", *(str(a) for a in args))

    def grab(self):
        self.run("scrot", "-o", "/tmp/computer.png")
        return Image.open(io.BytesIO(self.run("cat", "/tmp/computer.png"))).convert("RGB")

    def at(self, coordinate):
        return [coordinate[0] * SCALE, coordinate[1] * SCALE]

    def holding(self, modifiers, *actions):
        keys = modifiers.split("+") if modifiers else []
        return [*(a for k in keys for a in ("keydown", k)), *actions, *(a for k in reversed(keys) for a in ("keyup", k))]

    def act(self, name, args):
        if name == "screenshot":
            time.sleep(0.5)
            full = self.grab()
            return image(full.resize((full.width // SCALE, full.height // SCALE), Image.LANCZOS))
        if name == "zoom":
            x0, y0, x1, y1 = args["region"]
            return image(self.grab().crop((x0 * SCALE, y0 * SCALE, x1 * SCALE, y1 * SCALE)))
        if name in BUTTONS:
            button, repeat = BUTTONS[name]
            move = ["mousemove", *self.at(args["coordinate"])] if args.get("coordinate") else []
            self.xdotool(*self.holding(args.get("text"), *move, "click", "--repeat", repeat, "--delay", 80, button))
        elif name == "left_click_drag":
            self.xdotool(*self.holding(args.get("text"), "mousemove", *self.at(args["start_coordinate"]),
                                       "mousedown", 1, "mousemove", *self.at(args["coordinate"]), "mouseup", 1))
        elif name == "mouse_move":
            self.xdotool("mousemove", *self.at(args["coordinate"]))
        elif name == "left_mouse_down":
            self.xdotool("mousedown", 1)
        elif name == "left_mouse_up":
            self.xdotool("mouseup", 1)
        elif name == "cursor_position":
            where = dict(line.split("=") for line in self.xdotool("getmouselocation", "--shell").decode().split())
            return f"X={int(where['X']) // SCALE}, Y={int(where['Y']) // SCALE}"
        elif name == "scroll":
            move = ["mousemove", *self.at(args["coordinate"])] if args.get("coordinate") else []
            self.xdotool(*self.holding(args.get("text"), *move, "click", "--repeat", args["scroll_amount"],
                                       WHEEL[args["scroll_direction"]]))
        elif name == "type":
            self.xdotool("type", "--delay", 12, "--", args["text"])
        elif name == "key":
            self.xdotool("key", "--repeat", args.get("repeat", 1), "--", args["text"])
        elif name == "hold_key":
            self.xdotool("keydown", args["text"])
            time.sleep(args["duration"])
            self.xdotool("keyup", args["text"])
        elif name == "wait":
            time.sleep(args["duration"])
        else:
            raise ValueError(f"unknown computer action {name}")
        return "OK"


def image(img):
    buffer = io.BytesIO()
    img.save(buffer, "PNG")
    data = base64.standard_b64encode(buffer.getvalue()).decode()
    return [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}]


def cost(model, usage):
    per_in, per_out = PRICES[model]
    tokens_in = (usage.input_tokens + 1.25 * (usage.cache_creation_input_tokens or 0)
                 + 0.1 * (usage.cache_read_input_tokens or 0))
    return (tokens_in * per_in + usage.output_tokens * per_out) / 1e6


def logged(result):
    content = result["content"]
    if isinstance(content, list):
        content = [{"type": "image"} if part["type"] == "image" else part for part in content]
    return dict(result, content=content)


def run(container, model_alias, prompt, transcript, budget_usd=2.0):
    model = MODELS[model_alias]
    client = anthropic.Anthropic()
    desktop = Desktop(container)
    messages = [{"role": "user", "content": prompt}]
    spent, turns, answer = 0.0, 0, ""
    with transcript.open("w") as log:
        while turns < MAX_TURNS and spent < budget_usd:
            response = client.messages.create(model=model, max_tokens=16000, messages=messages,
                                              tools=[{"type": "computer_toolset_20260801"}],
                                              cache_control={"type": "ephemeral"})
            turns += 1
            spent += cost(model, response.usage)
            content = [block.to_dict() for block in response.content]
            messages.append({"role": "assistant", "content": content})
            log.write(json.dumps({"type": "assistant", "message": {"content": [
                dict(block, name=f"computer.{block['name']}") if block["type"] == "tool_use" else block
                for block in content]}}) + "\n")
            answer = "".join(block["text"] for block in content if block["type"] == "text") or answer
            results, failed = [], False
            for block in content:
                if block["type"] != "tool_use":
                    continue
                result = {"type": "tool_result", "tool_use_id": block["id"], "toolset_name": "computer"}
                if failed:
                    result.update(content=NOT_EXECUTED, is_error=True)
                else:
                    try:
                        result["content"] = desktop.act(block["name"], block["input"])
                    except (subprocess.SubprocessError, ValueError, KeyError, TypeError) as err:
                        result.update(content=f"Error: {err}", is_error=True)
                        failed = True
                results.append(result)
            if not results:
                break
            messages.append({"role": "user", "content": results})
            log.write(json.dumps({"type": "user", "message": {"content": [logged(r) for r in results]}}) + "\n")
        log.write(json.dumps({"type": "result", "total_cost_usd": round(spent, 4), "num_turns": turns,
                              "result": answer}) + "\n")
    return 0 if turns < MAX_TURNS and spent < budget_usd else "budget"
