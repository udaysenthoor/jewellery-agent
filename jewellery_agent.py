#!/usr/bin/env python3
"""
Jewellery shop agent: handles customer orders and orders given to goldsmiths.

Setup:
    pip install anthropic
    set ANTHROPIC_API_KEY=your_key_here        (Windows PowerShell: $env:ANTHROPIC_API_KEY="...")
Run:
    python jewellery_agent.py

Optional environment variables:
    ANTHROPIC_MODEL   model id (default: claude-haiku-5-5)
    JEWELLERY_DB      path to the SQLite file (default: jewellery.db)
"""
import datetime as dt
import json
import os
import sqlite3

from openai import OpenAI, APIError

DB_PATH = os.environ.get("JEWELLERY_DB", "jewellery.db")
# OpenRouter model id, set in OPENROUTER_MODEL. Use a model whose price is $0 on openrouter.ai/models
# and that supports tools. Example format: "vendor/model-name:free".
MODEL = os.environ.get("OPENROUTER_MODEL", "")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def make_client(api_key):
    return OpenAI(api_key=api_key, base_url=OPENROUTER_BASE_URL)


def pick_free_model(api_key):
    """Ask OpenRouter for its model list and return the first free model that supports tools.

    A model counts as free only if its prompt and completion prices are both 0
    and its id ends with ':free'.
    """
    import urllib.request
    req = urllib.request.Request(
        OPENROUTER_BASE_URL + "/models", headers={"Authorization": f"Bearer {api_key}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode("utf-8"))
    for m in data.get("data", []):
        price = m.get("pricing") or {}
        free = str(price.get("prompt")) == "0" and str(price.get("completion")) == "0"
        if free and m.get("id", "").endswith(":free") and "tools" in (m.get("supported_parameters") or []):
            return m["id"]
    raise RuntimeError("No free OpenRouter model with tool support was found right now.")

ORDER_STATUSES = [
    "received", "design", "awaiting_deposit", "in_production",
    "quality_check", "ready", "delivered", "cancelled",
]
JOB_STATUSES = ["assigned", "in_progress", "done", "returned"]
MIN_DEPOSIT_RATIO = 0.5  # business rule: 50% deposit before production starts

# ---------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT UNIQUE,
    email TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS goldsmiths (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, specialty TEXT,
    active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(id),
    item TEXT NOT NULL, metal TEXT, karat TEXT, weight_g REAL,
    stone_details TEXT, size TEXT, price REAL NOT NULL,
    deposit_paid REAL DEFAULT 0, due_date TEXT,
    status TEXT DEFAULT 'received', notes TEXT,
    created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(id),
    goldsmith_id INTEGER REFERENCES goldsmiths(id), task TEXT NOT NULL,
    instructions TEXT, due_date TEXT, status TEXT DEFAULT 'assigned',
    created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, entity TEXT, entity_id INTEGER,
    message TEXT, at TEXT);
"""


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with db() as c:
        c.executescript(SCHEMA)


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def log(conn, entity, entity_id, message):
    conn.execute(
        "INSERT INTO events (entity, entity_id, message, at) VALUES (?,?,?,?)",
        (entity, entity_id, message, now()),
    )


def rows(cur):
    return [dict(r) for r in cur.fetchall()]


def one(conn, sql, args=()):
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def require_date(value, field):
    try:
        return dt.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a date in YYYY-MM-DD format, got {value!r}")


# ---------------------------------------------------------------- tools: customers

def add_customer(name, phone, email=None):
    with db() as c:
        cur = c.execute(
            "INSERT INTO customers (name, phone, email, created_at) VALUES (?,?,?,?)",
            (name, phone, email, now()),
        )
        log(c, "customer", cur.lastrowid, f"Customer {name} added")
        return {"customer_id": cur.lastrowid, "name": name, "phone": phone}


def find_customer(query):
    like = f"%{query}%"
    with db() as c:
        return rows(c.execute(
            "SELECT * FROM customers WHERE name LIKE ? OR phone LIKE ? LIMIT 20",
            (like, like),
        ))


# ---------------------------------------------------------------- tools: orders

def create_order(customer_id, item, price, due_date, metal=None, karat=None,
                 weight_g=None, stone_details=None, size=None, notes=None):
    due = require_date(due_date, "due_date")
    with db() as c:
        if not one(c, "SELECT id FROM customers WHERE id=?", (customer_id,)):
            return {"error": f"customer {customer_id} not found"}
        ts = now()
        cur = c.execute(
            """INSERT INTO orders (customer_id, item, metal, karat, weight_g, stone_details,
               size, price, due_date, status, notes, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,'received',?,?,?)""",
            (customer_id, item, metal, karat, weight_g, stone_details, size,
             price, due, notes, ts, ts),
        )
        log(c, "order", cur.lastrowid, f"Order created: {item}, price {price}, due {due}")
        return {"order_id": cur.lastrowid, "status": "received", "due_date": due}


def record_payment(order_id, amount):
    with db() as c:
        o = one(c, "SELECT * FROM orders WHERE id=?", (order_id,))
        if not o:
            return {"error": f"order {order_id} not found"}
        if amount <= 0:
            return {"error": "amount must be positive"}
        new_paid = o["deposit_paid"] + amount
        if new_paid > o["price"]:
            return {"error": f"payment would exceed the order price "
                             f"(paid {o['deposit_paid']} of {o['price']})"}
        c.execute("UPDATE orders SET deposit_paid=?, updated_at=? WHERE id=?",
                  (new_paid, now(), order_id))
        log(c, "order", order_id, f"Payment {amount} recorded")
        balance = o["price"] - new_paid
        return {"order_id": order_id, "total_paid": new_paid, "balance_due": balance}


def update_order_status(order_id, status):
    if status not in ORDER_STATUSES:
        return {"error": f"status must be one of {ORDER_STATUSES}"}
    with db() as c:
        o = one(c, "SELECT * FROM orders WHERE id=?", (order_id,))
        if not o:
            return {"error": f"order {order_id} not found"}
        # Rule 1: production needs the minimum deposit.
        if status == "in_production" and o["deposit_paid"] < o["price"] * MIN_DEPOSIT_RATIO:
            needed = o["price"] * MIN_DEPOSIT_RATIO
            return {"error": f"deposit too low: paid {o['deposit_paid']}, "
                             f"need at least {needed:.2f} before production"}
        # Rule 2: delivery needs full payment.
        if status == "delivered" and o["deposit_paid"] < o["price"]:
            return {"error": f"balance of {o['price'] - o['deposit_paid']:.2f} "
                             "must be paid before delivery"}
        c.execute("UPDATE orders SET status=?, updated_at=? WHERE id=?",
                  (status, now(), order_id))
        log(c, "order", order_id, f"Status changed from {o['status']} to {status}")
        return {"order_id": order_id, "status": status}


def list_orders(status=None, overdue_only=False):
    sql = ("SELECT o.id, o.item, o.status, o.price, o.deposit_paid, o.due_date, "
           "c.name AS customer FROM orders o JOIN customers c ON c.id=o.customer_id WHERE 1=1")
    args = []
    if status:
        sql += " AND o.status=?"
        args.append(status)
    if overdue_only:
        sql += " AND o.due_date < ? AND o.status NOT IN ('delivered','cancelled')"
        args.append(dt.date.today().isoformat())
    sql += " ORDER BY o.due_date LIMIT 100"
    with db() as c:
        return rows(c.execute(sql, args))


def get_order(order_id):
    with db() as c:
        o = one(c, "SELECT * FROM orders WHERE id=?", (order_id,))
        if not o:
            return {"error": f"order {order_id} not found"}
        o["balance_due"] = o["price"] - o["deposit_paid"]
        o["jobs"] = rows(c.execute(
            """SELECT j.*, g.name AS goldsmith FROM jobs j
               LEFT JOIN goldsmiths g ON g.id=j.goldsmith_id WHERE j.order_id=?""",
            (order_id,)))
        return o


# ---------------------------------------------------------------- tools: goldsmiths and jobs

def add_goldsmith(name, specialty=None):
    with db() as c:
        cur = c.execute("INSERT INTO goldsmiths (name, specialty) VALUES (?,?)",
                        (name, specialty))
        log(c, "goldsmith", cur.lastrowid, f"Goldsmith {name} added")
        return {"goldsmith_id": cur.lastrowid, "name": name}


def list_goldsmiths():
    with db() as c:
        return rows(c.execute("SELECT * FROM goldsmiths WHERE active=1"))


def assign_job(order_id, goldsmith_id, task, due_date, instructions=None):
    due = require_date(due_date, "due_date")
    with db() as c:
        o = one(c, "SELECT * FROM orders WHERE id=?", (order_id,))
        if not o:
            return {"error": f"order {order_id} not found"}
        g = one(c, "SELECT * FROM goldsmiths WHERE id=? AND active=1", (goldsmith_id,))
        if not g:
            return {"error": f"active goldsmith {goldsmith_id} not found"}
        if o["status"] in ("delivered", "cancelled"):
            return {"error": f"cannot assign work to a {o['status']} order"}
        ts = now()
        cur = c.execute(
            """INSERT INTO jobs (order_id, goldsmith_id, task, instructions, due_date,
               status, created_at, updated_at) VALUES (?,?,?,?,?,'assigned',?,?)""",
            (order_id, goldsmith_id, task, instructions, due, ts, ts))
        log(c, "job", cur.lastrowid,
            f"Order {order_id} '{task}' assigned to {g['name']}, due {due}")
        return {"job_id": cur.lastrowid, "goldsmith": g["name"], "due_date": due}


def update_job(job_id, status):
    if status not in JOB_STATUSES:
        return {"error": f"status must be one of {JOB_STATUSES}"}
    with db() as c:
        j = one(c, "SELECT * FROM jobs WHERE id=?", (job_id,))
        if not j:
            return {"error": f"job {job_id} not found"}
        c.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?",
                  (status, now(), job_id))
        log(c, "job", job_id, f"Status changed from {j['status']} to {status}")
        remaining = one(c, "SELECT COUNT(*) AS n FROM jobs WHERE order_id=? "
                           "AND status != 'done'", (j["order_id"],))["n"]
        hint = None
        if status == "done" and remaining == 0:
            hint = "All jobs for this order are done. Consider moving the order to quality_check."
        return {"job_id": job_id, "status": status, "open_jobs_on_order": remaining, "hint": hint}


def list_jobs(goldsmith_id=None, open_only=True):
    sql = ("SELECT j.id, j.order_id, j.task, j.status, j.due_date, g.name AS goldsmith "
           "FROM jobs j JOIN goldsmiths g ON g.id=j.goldsmith_id WHERE 1=1")
    args = []
    if goldsmith_id:
        sql += " AND j.goldsmith_id=?"
        args.append(goldsmith_id)
    if open_only:
        sql += " AND j.status != 'done'"
    sql += " ORDER BY j.due_date LIMIT 100"
    with db() as c:
        return rows(c.execute(sql, args))


# ---------------------------------------------------------------- tools: daily report

def daily_report(day=None):
    day = require_date(day, "day") if day else dt.date.today().isoformat()
    with db() as c:
        due_jobs = rows(c.execute(
            """SELECT j.id, j.order_id, j.task, j.status, g.name AS goldsmith
               FROM jobs j JOIN goldsmiths g ON g.id=j.goldsmith_id
               WHERE j.due_date=? AND j.status != 'done'""", (day,)))
        overdue_orders = rows(c.execute(
            """SELECT o.id, o.item, o.status, o.due_date, c.name AS customer
               FROM orders o JOIN customers c ON c.id=o.customer_id
               WHERE o.due_date < ? AND o.status NOT IN ('delivered','cancelled')
               ORDER BY o.due_date""", (day,)))
        # Payments are not logged separately, so use the events log for today's payments.
        payments = rows(c.execute(
            """SELECT entity_id AS order_id, message, at FROM events
               WHERE message LIKE 'Payment %' AND substr(at,1,10)=?""", (day,)))
        return {
            "day": day,
            "jobs_due_today": due_jobs,
            "overdue_orders": overdue_orders,
            "payments_today": payments,
        }


# ---------------------------------------------------------------- tool registry

TOOL_FUNCS = {
    "daily_report": daily_report,
    "add_customer": add_customer,
    "find_customer": find_customer,
    "create_order": create_order,
    "record_payment": record_payment,
    "update_order_status": update_order_status,
    "list_orders": list_orders,
    "get_order": get_order,
    "add_goldsmith": add_goldsmith,
    "list_goldsmiths": list_goldsmiths,
    "assign_job": assign_job,
    "update_job": update_job,
    "list_jobs": list_jobs,
}


def _obj(props, required):
    return {"type": "object", "properties": props, "required": required}


_S = {"type": "string"}
_I = {"type": "integer"}
_N = {"type": "number"}

TOOLS = [
    {"name": "add_customer", "description": "Register a new customer.",
     "input_schema": _obj({"name": _S, "phone": _S, "email": _S}, ["name", "phone"])},
    {"name": "find_customer", "description": "Search customers by name or phone.",
     "input_schema": _obj({"query": _S}, ["query"])},
    {"name": "create_order", "description": "Create a customer order. Dates are YYYY-MM-DD.",
     "input_schema": _obj({
         "customer_id": _I, "item": _S, "price": _N, "due_date": _S,
         "metal": _S, "karat": _S, "weight_g": _N, "stone_details": _S,
         "size": _S, "notes": _S}, ["customer_id", "item", "price", "due_date"])},
    {"name": "record_payment", "description": "Record a deposit or balance payment on an order.",
     "input_schema": _obj({"order_id": _I, "amount": _N}, ["order_id", "amount"])},
    {"name": "update_order_status", "description": (
        "Move an order to a new status. 'in_production' needs at least 50% deposit; "
        "'delivered' needs full payment."),
     "input_schema": _obj({"order_id": _I, "status": {"type": "string", "enum": ORDER_STATUSES}},
                          ["order_id", "status"])},
    {"name": "list_orders", "description": "List orders, optionally by status or overdue only.",
     "input_schema": _obj({"status": _S, "overdue_only": {"type": "boolean"}}, [])},
    {"name": "get_order", "description": "Get full order details including goldsmith jobs and balance.",
     "input_schema": _obj({"order_id": _I}, ["order_id"])},
    {"name": "add_goldsmith", "description": "Add a goldsmith to the workshop.",
     "input_schema": _obj({"name": _S, "specialty": _S}, ["name"])},
    {"name": "list_goldsmiths", "description": "List active goldsmiths.",
     "input_schema": _obj({}, [])},
    {"name": "assign_job", "description": (
        "Give a piece of work for an order to a goldsmith (e.g. casting, setting stones, polishing)."),
     "input_schema": _obj({"order_id": _I, "goldsmith_id": _I, "task": _S,
                           "due_date": _S, "instructions": _S},
                          ["order_id", "goldsmith_id", "task", "due_date"])},
    {"name": "update_job", "description": "Update a goldsmith job's status.",
     "input_schema": _obj({"job_id": _I,
                           "status": {"type": "string", "enum": JOB_STATUSES}},
                          ["job_id", "status"])},
    {"name": "list_jobs", "description": "List goldsmith jobs, by default only open ones.",
     "input_schema": _obj({"goldsmith_id": _I, "open_only": {"type": "boolean"}}, [])},
    {"name": "daily_report", "description": (
        "Summary for a day (default today): jobs due, overdue orders, payments received."),
     "input_schema": _obj({"day": _S}, [])},
]

SYSTEM = f"""You are the operations assistant for a jewellery shop. You manage two things:
1. Customer orders (customers, custom or repair pieces, deposits, balances, due dates).
2. Work given to goldsmiths (jobs such as casting, setting, polishing, engraving).

Rules you must follow:
- Always look up existing customers with find_customer before adding a new one, to avoid duplicates.
- Production starts only after at least {int(MIN_DEPOSIT_RATIO*100)}% deposit. Delivery requires full payment.
- When an order is created, ask for anything essential that is missing (item, price, due date, phone).
- Confirm amounts and dates back to the staff member before recording payments or assigning work
  if the request is ambiguous.
- Use today's date ({dt.date.today().isoformat()}) to interpret relative dates like "next Friday".
- Be brief and practical. Quote order and job IDs so staff can refer to them.
- If a tool returns an error, explain it plainly and suggest the fix. Do not invent data."""


# ---------------------------------------------------------------- agent loop

OPENAI_TOOLS = [
    {"type": "function",
     "function": {"name": t["name"], "description": t["description"],
                  "parameters": t["input_schema"]}}
    for t in TOOLS
]


def run_turn(client, messages):
    """Run one user turn, executing tools until the model gives a final answer.

    `messages` holds the conversation without the system prompt; it is added on each call.
    """
    while True:
        resp = client.chat.completions.create(
            model=MODEL, max_tokens=2048, tools=OPENAI_TOOLS,
            messages=[{"role": "system", "content": SYSTEM}] + messages)
        msg = resp.choices[0].message
        entry = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            entry["tool_calls"] = [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                for tc in msg.tool_calls
            ]
        messages.append(entry)
        if not msg.tool_calls:
            return msg.content or ""

        for tc in msg.tool_calls:
            fn = TOOL_FUNCS.get(tc.function.name)
            try:
                if fn is None:
                    raise ValueError(f"unknown tool {tc.function.name}")
                args = json.loads(tc.function.arguments or "{}")
                out = fn(**args)
            except Exception as exc:  # return errors to the model so it can recover
                out = {"error": str(exc)}
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": json.dumps(out, default=str),
            })


def main():
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("Set OPENROUTER_API_KEY first.")
    init_db()
    client = make_client(os.environ["OPENROUTER_API_KEY"])
    messages = []
    print("Jewellery shop agent ready. Type 'exit' to quit.\n")
    while True:
        try:
            user = input("staff> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not user:
            continue
        if user.lower() in ("exit", "quit"):
            break
        messages.append({"role": "user", "content": user})
        try:
            answer = run_turn(client, messages)
        except APIError as exc:
            print(f"[API error] {exc}")
            messages.pop()  # drop the failed user turn so history stays valid
            continue
        print(f"\nagent> {answer}\n")


if __name__ == "__main__":
    main()
