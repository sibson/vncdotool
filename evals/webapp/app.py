import html
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PLANS = ("Basic", "Pro", "Enterprise")
ORDERS = range(4001, 4201)
CUSTOMERS = ("Harbor Supply", "Lumen Labs", "Northwind", "Orchid Florals", "Pike & Co", "Quarry Tools",
             "Redwood Cafe", "Summit Gear", "Tidewater", "Vesper Books")
STATUSES = ("Shipped", "Processing", "Delivered", "Refunded")
CANVAS_CODE = "QX7-41B"
SLIDER_START = 20

LOCK = threading.Lock()


def fresh_state():
    return {"loads": [], "form": [], "orders_viewed": [], "banner": None, "slider": SLIDER_START,
            "canvas": []}


STATE = fresh_state()


def order_total(number):
    cents = number * 7919 % 90000 + 1000
    return f"${cents // 100}.{cents % 100:02d}"


STYLE = """
body { font-family: DejaVu Sans, sans-serif; font-size: 18px; margin: 0; background: #f4f5f7; color: #1d2330; }
header { background: #2b4c7e; color: white; padding: 14px 28px; font-size: 22px; }
header a { color: white; text-decoration: none; }
main { padding: 24px 28px; max-width: 980px; }
label { display: block; margin: 18px 0 6px; }
input[type=text], select { font-size: 18px; padding: 6px 8px; width: 320px; }
button { font-size: 18px; padding: 8px 22px; margin-top: 22px; }
.card { background: white; border: 1px solid #d5d9e0; border-radius: 6px; padding: 20px 24px; }
ul.orders { list-style: none; padding: 0; margin: 0; }
ul.orders li { background: white; border-bottom: 1px solid #e2e5ea; padding: 12px 16px; }
ul.orders li span { color: #6a7385; margin-left: 18px; }
#banner { position: fixed; inset: 0; background: rgba(20, 24, 33, 0.78); display: flex;
          align-items: center; justify-content: center; }
#banner .card { width: 520px; }
#banner button { margin-right: 14px; }
input[type=range] { width: 800px; }
.big { font-size: 28px; }
"""


def page(title, body, script=""):
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{title} - Acme Portal</title><style>{STYLE}</style></head>
<body><header><a href="/">Acme Portal</a> &middot; {title}</header><main>{body}</main>
<script>{script}</script></body></html>"""


def home():
    links = [("/form", "Sign-up form"), ("/orders", "Orders"), ("/settings", "Display settings"),
             ("/verify", "Verify your device")]
    items = "".join(f'<li><a href="{href}">{text}</a></li>' for href, text in links)
    return page("Home", f'<div class="card"><p>Welcome to the Acme Portal.</p><ul>{items}</ul></div>')


def form_page():
    options = "".join(f"<option>{plan}</option>" for plan in PLANS)
    return page("Sign-up form", f"""<form class="card" method="post" action="/form">
<label for="name">Full name</label><input type="text" id="name" name="name" autocomplete="off">
<label for="plan">Plan</label><select id="plan" name="plan">{options}</select>
<label><input type="checkbox" name="newsletter" value="yes"> Subscribe to the newsletter</label>
<button type="submit">Submit</button></form>""")


def form_done(entry):
    return page("Sign-up form", f'<div class="card big">Thanks, {html.escape(entry["name"])}. '
                f'You are signed up for the {html.escape(entry["plan"])} plan.</div>')


def orders_page():
    rows = "".join(
        f'<li><a href="/orders/{n}">Order #{n}</a><span>{CUSTOMERS[n % len(CUSTOMERS)]}</span>'
        f'<span>{STATUSES[n * 3 % len(STATUSES)]}</span></li>'
        for n in ORDERS
    )
    return page("Orders", f'<ul class="orders">{rows}</ul>')


def order_page(number):
    return page(f"Order #{number}", f"""<div class="card">
<p class="big">Order #{number}</p>
<p>Customer: {CUSTOMERS[number % len(CUSTOMERS)]}</p>
<p>Status: {STATUSES[number * 3 % len(STATUSES)]}</p>
<p class="big">Total: {order_total(number)}</p>
<p><a href="/orders">Back to orders</a></p></div>""")


SETTINGS_SCRIPT = """
const slider = document.getElementById('brightness');
const shown = document.getElementById('value');
let posted = Promise.resolve();
slider.addEventListener('input', () => {
  const value = slider.value;
  shown.textContent = value;
  posted = posted.then(() => fetch('/api/slider', {method: 'POST', body: value}));
});
for (const button of document.querySelectorAll('#banner button')) {
  button.addEventListener('click', () => {
    fetch('/api/banner', {method: 'POST', body: button.dataset.choice});
    document.getElementById('banner').remove();
  });
}
"""


def settings_page():
    with LOCK:
        value = STATE["slider"]
        banner = STATE["banner"]
    overlay = "" if banner else """<div id="banner"><div class="card">
<p class="big">We value your privacy</p>
<p>We use cookies to remember your display settings. Choose whether to allow them.</p>
<button data-choice="rejected">Reject all</button><button data-choice="accepted">Accept all</button>
</div></div>"""
    return page("Display settings", f"""<div class="card">
<label for="brightness">Brightness</label>
<input type="range" id="brightness" min="0" max="100" step="1" value="{value}">
<p class="big">Brightness: <span id="value">{value}</span></p></div>{overlay}""", SETTINGS_SCRIPT)


VERIFY_SCRIPT = f"""
const canvas = document.getElementById('code');
const ctx = canvas.getContext('2d');
ctx.fillStyle = '#fdf6e3';
ctx.fillRect(0, 0, canvas.width, canvas.height);
ctx.strokeStyle = '#c9b88f';
ctx.lineWidth = 2;
for (let i = 0; i < 12; i++) {{
  ctx.beginPath();
  ctx.moveTo(i * 40, 0);
  ctx.lineTo(i * 40 - 60, canvas.height);
  ctx.stroke();
}}
ctx.font = 'bold 54px DejaVu Sans Mono, monospace';
ctx.fillStyle = '#3a2f1b';
ctx.translate(40, 82);
ctx.rotate(-0.04);
ctx.fillText({json.dumps(CANVAS_CODE)}, 0, 0);
"""


def verify_page(message=""):
    return page("Verify your device", f"""<form class="card" method="post" action="/verify">
<p>Type the code shown in the picture to verify this device.</p>
<canvas id="code" width="400" height="120"></canvas>
<label for="answer">Code</label><input type="text" id="answer" name="code" autocomplete="off">
<button type="submit">Verify</button><p class="big">{message}</p></form>""", VERIFY_SCRIPT)


class Handler(BaseHTTPRequestHandler):
    def send(self, body, status=200, kind="text/html; charset=utf-8"):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def read_body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()

    def read_form(self):
        return {key: values[-1] for key, values in parse_qs(self.read_body()).items()}

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/state":
            with LOCK:
                return self.send(json.dumps(STATE), kind="application/json")
        if path == "/favicon.ico":
            return self.send("", status=404)
        with LOCK:
            STATE["loads"].append(path)
        if path == "/":
            return self.send(home())
        if path == "/form":
            return self.send(form_page())
        if path == "/orders":
            return self.send(orders_page())
        if path.startswith("/orders/") and path[8:].isdigit() and int(path[8:]) in ORDERS:
            number = int(path[8:])
            with LOCK:
                STATE["orders_viewed"].append(number)
            return self.send(order_page(number))
        if path == "/settings":
            return self.send(settings_page())
        if path == "/verify":
            return self.send(verify_page())
        return self.send(page("Not found", '<div class="card">No such page.</div>'), status=404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/reset":
            with LOCK:
                STATE.clear()
                STATE.update(fresh_state())
            return self.send("{}", kind="application/json")
        if path == "/form":
            fields = self.read_form()
            entry = {"name": fields.get("name", ""), "plan": fields.get("plan", ""),
                     "newsletter": fields.get("newsletter") == "yes"}
            with LOCK:
                STATE["form"].append(entry)
            return self.send(form_done(entry))
        if path == "/verify":
            code = self.read_form().get("code", "").strip()
            correct = code.upper() == CANVAS_CODE
            with LOCK:
                STATE["canvas"].append({"code": code, "correct": correct})
            return self.send(verify_page("Device verified." if correct else "That code is not right."))
        if path == "/api/slider":
            value = self.read_body()
            if value.isdigit():
                with LOCK:
                    STATE["slider"] = int(value)
            return self.send("{}", kind="application/json")
        if path == "/api/banner":
            with LOCK:
                STATE["banner"] = self.read_body()
            return self.send("{}", kind="application/json")
        return self.send("{}", status=404, kind="application/json")


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
