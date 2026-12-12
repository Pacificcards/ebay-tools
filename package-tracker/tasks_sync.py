"""
Google Tasks: dedup index, task formatting, and the create / update / skip plan.
Everything except TasksClient is pure logic.

Task model (one task per order, split per extra package):
  - Order confirmation -> one task per order.
  - First shipment     -> that task gains tracking info.
  - Each extra package -> its own task, "(k of n)".

Tasks carry no machine-readable labels: which task belongs to which order/package is
kept in Supabase (package_tracker_tasks), so the description can be edited freely.

User edits are protected (decided 2026-11-30). For each task Supabase also keeps what the
tool last wrote ("written"); a difference on the next run is the user's edit:
  - title: once the user changes it, the tool never changes it again
  - notes: merged line by line - the tool's own lines are updated, lines the user added stay
    where they are, and a tool line the user edited or deleted is left alone until the tool
    has new information for that line (e.g. the status line changing to "Delivered")
  - due date: the user's date stands until there is new carrier information (a carrier email
    or a changed carrier-lookup ETA since the edit) or the package is delivered
Tasks with no record yet (created before this) are tool-owned for one last update.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

import config
from extract import AMAZON_TRACKING_PREFIX
from orders import Order, Shipment

API = "https://tasks.googleapis.com/tasks/v1"
ETA_UNAVAILABLE = "No ETA - check tracking"
NO_ITEMS_TITLE_PREFIX = "Order #"      # title render() falls back to when an order has no items


# ── Index ────────────────────────────────────────────────────────────────────

def is_closed(task: dict) -> bool:
    """Completed or deleted by the user: never touched, never recreated."""
    return task.get("status") == "completed" or bool(task.get("deleted"))


@dataclass
class TaskIndex:
    by_tracking: dict = field(default_factory=dict)   # tracking -> task
    by_order: dict = field(default_factory=dict)      # (merchant, order#) -> [(task, link)]
    links_by_task: dict = field(default_factory=dict)  # task id -> link

    @classmethod
    def build(cls, tasks: list[dict], links: list[dict]) -> "TaskIndex":
        """links: rows of package_tracker_tasks {task_id, merchant, order_number, tracking}.

        A linked task no longer returned by the API (deleted and purged) counts as deleted,
        so it is never recreated.
        """
        by_id = {t["id"]: t for t in tasks}
        index = cls()
        for link in links:
            task = by_id.get(link["task_id"], {"id": link["task_id"], "deleted": True})
            index.links_by_task[link["task_id"]] = link
            if link.get("tracking"):
                index.by_tracking[link["tracking"]] = task
            index.by_order.setdefault((link["merchant"], link["order_number"]), []).append((task, link))
        return index


# ── Formatting ───────────────────────────────────────────────────────────────

def fmt_date(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def fmt_short(d: date) -> str:
    return f"{d:%b} {d.day}"


def _trusted_url(url: str | None) -> bool:
    """Only https links on an allow-listed retailer or carrier domain (the URL came from
    email text, so anything else could be a planted phishing link)."""
    if not url:
        return False
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    domains = {d for _, d, _ in config.ALLOWED_SENDERS} | config.CARRIER_DOMAINS
    # a retailer's sending subdomain (e.g. notify.macys.com) also trusts its parent domain
    domains |= {".".join(d.split(".")[-2:]) for d in domains}
    return parsed.scheme == "https" and any(host == d or host.endswith("." + d) for d in domains)


_UPS_RE = re.compile(r"1Z[0-9A-Z]{16}", re.I)
_USPS_RE = re.compile(r"(9[1-5]\d{20}|420\d{5}(\d{4})?9[1-5]\d{20})")
_FEDEX_RE = re.compile(r"\d{12}|\d{15}")
CARRIER_LABELS = {"fedex": "Fd", "ups": "UPS", "usps": "USPS", "dhl": "DHL", "amazon": "Amazon"}


def carrier_key(sh: Shipment) -> str | None:
    """fedex / ups / usps / dhl / amazon from the carrier the email named, else from the
    tracking number's format; None when unknown."""
    name = (sh.carrier or "").lower()
    if "fedex" in name:
        return "fedex"
    if "usps" in name or "postal" in name:
        return "usps"
    if re.search(r"\bups\b", name):
        return "ups"
    if "dhl" in name:
        return "dhl"
    if "amazon" in name or sh.tracking.startswith(AMAZON_TRACKING_PREFIX):
        return "amazon"
    if name:
        return None
    if _UPS_RE.fullmatch(sh.tracking):
        return "ups"
    if _USPS_RE.fullmatch(sh.tracking):
        return "usps"
    if _FEDEX_RE.fullmatch(sh.tracking):
        return "fedex"
    return None


def carrier_label(sh: Shipment) -> str | None:
    key = carrier_key(sh)
    if key:
        return CARRIER_LABELS[key]
    return (sh.carrier or "").strip() or None


def tracking_link(sh: Shipment) -> str:
    pattern = config.CARRIER_TRACKING_URL_PATTERNS.get(carrier_key(sh) or "")
    if pattern:
        return pattern.format(tracking=sh.tracking)
    return sh.tracking_url if _trusted_url(sh.tracking_url) else ""


def _items(order: Order, sh: Shipment | None) -> list[tuple[str, int]]:
    if sh and sh.items:
        by_name = {v["name"]: v["qty"] for v in order.items.values()}
        return [(n, by_name.get(n, 1)) for n in sh.items]
    return [(v["name"], v["qty"]) for v in order.items.values()]


def render_title(order: Order, sh: Shipment | None, index: int, count: int) -> str:
    """[2x Item, Item] - [Retailer] (k of n)"""
    items = (", ".join(f"{q}x {n}" if q > 1 else n for n, q in _items(order, sh))
             or f"{NO_ITEMS_TITLE_PREFIX}{order.order_number}")
    title = f"{items} - {order.merchant}"
    if count > 1:
        title += f" ({index} of {count})"
    return title


def render_lines(order: Order, sh: Shipment | None, status_line: str | None) -> list[tuple[str, str]]:
    """The tool's note lines as (kind, text):
        [status line, if any]
        confirmation: [Order #] - [Retailer] / [Order date]
        shipped:      [Carrier] - [Tracking #] / [Tracking link] / [Order #] - [Retailer]
        Amazon:       Amazon - [Track package link] / [Order #] - Amazon
    """
    lines = [("status", status_line)] if status_line else []
    order_line = ("order", f"{order.order_number} - {order.merchant}")
    if sh is None:
        return lines + [order_line, ("date", fmt_date(order.order_date))]
    link = tracking_link(sh)
    if sh.tracking.startswith(AMAZON_TRACKING_PREFIX):
        return lines + [("tracking", f"Amazon - {link}" if link else "Amazon"), order_line]
    label = carrier_label(sh)
    lines.append(("tracking", f"{label} - {sh.tracking}" if label else sh.tracking))
    if link:
        lines.append(("link", link))
    return lines + [order_line]


def render(order: Order, sh: Shipment | None, index: int, count: int,
           status_line: str | None) -> tuple[str, str]:
    """(title, notes) as the tool would write them on a fresh task."""
    return (render_title(order, sh, index, count),
            "\n".join(text for _, text in render_lines(order, sh, status_line)))


def _cancel_line(order: Order) -> str:
    amount = (order.refund_amount or "").strip().lstrip("$")
    return f"Cancelled - refunded ${amount}" if amount else "Cancelled"


def _existing_due(task: dict | None) -> date | None:
    if task and task.get("due"):
        return date.fromisoformat(task["due"][:10])
    return None


def shipment_due(sh: Shipment, lookup: dict | None, fallback: date | None,
                 order_eta: date | None = None) -> date | None:
    if sh.status == "delivered":
        return sh.delivered_on
    if lookup and lookup.get("eta"):
        return lookup["eta"]                         # a live carrier lookup beats every email
    if sh.status == "out_for_delivery":
        return sh.ofd_date
    # the order's own estimate (e.g. confirmation "Arrives by Oct 2") when the shipping
    # email itself gives no date
    return sh.eta or order_eta or fallback


# ── User-edit protection ─────────────────────────────────────────────────────

_STATUS_LINE_RE = re.compile(r"(Delivered [A-Z][a-z]{2} \d{1,2}|Cancelled( - refunded \$\S+)?|"
                             + re.escape(ETA_UNAVAILABLE) + ")")
_DATE_LINE_RE = re.compile(r"[A-Z][a-z]{2} \d{1,2}, \d{4}")


def _looks_like_tool_line(line: str, order: Order, sh: Shipment | None) -> bool:
    """For tasks written before edits were recorded: is this line one the old tool wrote?"""
    line = line.strip()
    known = {order.order_number, f"{order.order_number} - {order.merchant}"}
    if sh:
        known |= {sh.tracking, sh.tracking_url or ""}     # the old tracking link held the number
    return (line in known or bool(_STATUS_LINE_RE.fullmatch(line))
            or bool(_DATE_LINE_RE.fullmatch(line)) or bool(sh and sh.tracking in line))


def merge_notes(current: str, record: dict | None, desired: list[tuple[str, str]],
                order: Order, sh: Shipment | None) -> tuple[str, dict]:
    """(notes to write, {"lines": {kind: text}, "taken": [kinds]} to record)."""
    cur_lines = current.splitlines() if current else []
    want = dict(desired)
    if record is None:                                   # first sight: classify the old lines
        user = [l for l in cur_lines if l.strip() and not _looks_like_tool_line(l, order, sh)]
        return "\n".join([t for _, t in desired] + user), {"lines": want, "taken": []}

    old = record.get("lines") or {}
    taken = set(record.get("taken") or [])
    present = set(cur_lines)
    taken |= {k for k, t in old.items() if t not in present}          # user edited / deleted it
    taken = {k for k in taken if want.get(k) == old.get(k)}           # tool has news: line is back
    emit = [t for k, t in desired if k not in taken]
    replaced = {t for k, t in old.items() if k not in taken}
    out, inserted = [], False
    for line in cur_lines:
        if line in replaced or line in emit:              # never show the same line twice
            if not inserted:
                out += emit
                inserted = True
            continue
        out.append(line)
    if not inserted:
        out = emit + out
    # a line stays "taken" only while the tool's text for it is unchanged, so recording the
    # tool's current text is enough to notice when it has news
    return "\n".join(out), {"lines": want, "taken": sorted(taken)}


def resolve_due(task: dict | None, record: dict | None, tool_due: date | None,
                fingerprint: tuple, delivered: bool) -> tuple[date | None, dict]:
    """(due date to write, due-state to record). fingerprint = carrier info right now:
    (latest carrier email date, carrier-lookup ETA), each None when unknown."""
    fresh = {"due": _iso(tool_due), "user_due": False, "user_fp": None}
    if not task or record is None:
        return tool_due, fresh
    current = _existing_due(task)
    user, saved_fp = record.get("user_due", False), record.get("user_fp")
    if _iso(current) != record.get("due"):              # changed since the tool last saw it
        user, saved_fp = True, [_iso(x) for x in fingerprint]
    if user:
        news = any(now is not None and _iso(now) != before
                   for now, before in zip(fingerprint, saved_fp or [None, None]))
        if not (delivered or news):
            return current, {"due": _iso(current), "user_due": True, "user_fp": saved_fp}
    return tool_due, fresh


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


# ── Planning ─────────────────────────────────────────────────────────────────

@dataclass
class Action:
    kind: str                 # create | update | unchanged | skip_closed | skip_no_task
    title: str
    notes: str = ""
    due: date | None = None
    task: dict | None = None
    eta_unavailable: bool = False
    link: dict | None = None  # {merchant, order_number, tracking} to store for this task
    relink: bool = False      # existing task's stored link needs its tracking set
    record: dict | None = None        # what the tool wrote (for edit detection next run)
    record_changed: bool = False


def _decide(task: dict | None, record: dict | None, title: str, desired: list[tuple[str, str]],
            due: date | None, due_state: dict, link: dict, order: Order, sh: Shipment | None,
            no_task_needed: bool, eta_unavailable: bool = False, relink: bool = False) -> Action:
    if task and is_closed(task):
        return Action("skip_closed", title, task=task)
    if not task:
        if no_task_needed:
            return Action("skip_no_task", title)
        notes = "\n".join(t for _, t in desired)
        rec = {"title": title, "title_locked": False, "lines": dict(desired), "taken": [], **due_state}
        return Action("create", title, notes, due, eta_unavailable=eta_unavailable, link=link,
                      record=rec, record_changed=True)

    locked = bool(record) and (record.get("title_locked") or task.get("title") != record.get("title"))
    final_title = task.get("title") if locked else title
    notes, note_state = merge_notes(task.get("notes") or "", record, desired, order, sh)
    rec = {"title": final_title, "title_locked": locked, **note_state, **due_state}
    changed = (task.get("title") != final_title or (task.get("notes") or "") != notes
               or _existing_due(task) != due)
    return Action("update" if changed or relink else "unchanged", final_title, notes, due, task,
                  eta_unavailable, link, relink, rec, rec != record)


def _record(index: "TaskIndex", task: dict | None) -> dict | None:
    link = index.links_by_task.get(task["id"]) if task else None
    return (link or {}).get("written")


def plan_order(order: Order, index: TaskIndex, lookups: dict) -> list[Action]:
    """lookups: {tracking: {"eta": date|None, "delivered_on": date|None}} from carrier_lookup."""
    order_tasks = index.by_order.get((order.merchant, order.order_number), [])
    # the confirmation-created task: this order's task with no tracking linked yet
    unassigned = [t for t, link in order_tasks if not link.get("tracking")]
    base_link = {"merchant": order.merchant, "order_number": order.order_number, "tracking": None}

    if not order.shipments:
        task = unassigned[0] if unassigned else None
        record = _record(index, task)
        delivered = bool(order.delivered_on)
        fallback = _from_iso((record or {}).get("due")) if record else _existing_due(task)
        tool_due = order.delivered_on or order.eta or fallback
        due, due_state = resolve_due(task, record, tool_due, (None, None), delivered)
        status = (_cancel_line(order) if order.cancelled
                  else f"Delivered {fmt_short(order.delivered_on)}" if delivered else None)
        return [_decide(task, record, render_title(order, None, 1, 1), render_lines(order, None, status),
                        due, due_state, base_link, order, None,
                        no_task_needed=order.cancelled or delivered)]

    actions = []
    shipments = list(order.shipments.values())
    for i, sh in enumerate(shipments, start=1):
        task = index.by_tracking.get(sh.tracking)
        relink = False
        if not task and unassigned:
            task = unassigned.pop(0)      # first package takes over the confirmation task
            relink = True
        record = _record(index, task)
        lookup = lookups.get(sh.tracking)
        if lookup and lookup.get("delivered_on"):
            sh.status, sh.delivered_on, sh.status_source = "delivered", lookup["delivered_on"], "lookup"
        elif lookup and lookup.get("eta") and sh.status == "delivered" and sh.status_source == "retailer":
            # the carrier still has it in transit: a retailer "delivered" doesn't override that
            sh.status, sh.delivered_on, sh.status_source = "in_transit", None, "lookup"

        delivered = sh.status == "delivered"
        fallback = _from_iso((record or {}).get("due")) if record else _existing_due(task)
        tool_due = shipment_due(sh, lookup, fallback, order.eta)
        fingerprint = (sh.carrier_ref, (lookup or {}).get("eta"))
        due, due_state = resolve_due(task, record, tool_due, fingerprint, delivered)
        eta_unavailable = due is None and not delivered and not order.cancelled
        if order.cancelled:
            status = _cancel_line(order)
        elif delivered:
            status = f"Delivered {fmt_short(sh.delivered_on)}"
        else:
            status = ETA_UNAVAILABLE if eta_unavailable else None

        actions.append(_decide(task, record, render_title(order, sh, i, len(shipments)),
                               render_lines(order, sh, status), due, due_state,
                               {**base_link, "tracking": sh.tracking}, order, sh,
                               no_task_needed=order.cancelled or delivered,
                               eta_unavailable=eta_unavailable, relink=relink))
    return actions


def _from_iso(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def needs_lookup(order: Order, sh: Shipment, index: TaskIndex) -> bool:
    """Open shipments are re-checked with the carrier every run, even when an email gave a
    date: carrier ETAs move after pickup, and the carrier reports delivery first. A package
    only the retailer calls delivered is checked too: the carrier outranks the retailer."""
    if order.cancelled or (sh.status == "delivered" and sh.status_source != "retailer"):
        return False
    task = index.by_tracking.get(sh.tracking)
    return not (task and is_closed(task))


def stale_open_tasks(tasks: list[dict], now: datetime) -> list[dict]:
    cutoff = now - timedelta(days=config.STALE_TASK_RECHECK_DAYS)
    return [t for t in tasks if not is_closed(t)
            and datetime.fromisoformat(t["updated"].replace("Z", "+00:00")) < cutoff]


def itemless_open_tasks(tasks: list[dict]) -> list[dict]:
    """Open tasks still showing the no-items fallback title. Their order is re-checked every
    run (not only once stale), so an order whose items were missed gets repaired as soon as
    extraction can read them, even if its emails are older than the search window."""
    return [t for t in tasks if not is_closed(t)
            and (t.get("title") or "").startswith(NO_ITEMS_TITLE_PREFIX)]


def recheck_open_tasks(tasks: list[dict], now: datetime, unrecorded: set = frozenset()) -> list[dict]:
    """Open tasks whose order gets an order-number Gmail search: stale ones, item-less ones,
    and ones with no edit record yet (each open task is rebuilt once after the 2026-11-30
    update, which also re-reads its emails under the current EXTRACT_VERSION)."""
    extra = [t for t in tasks if t["id"] in unrecorded and not is_closed(t)]
    wanted = {t["id"]: t for t in stale_open_tasks(tasks, now) + itemless_open_tasks(tasks) + extra}
    return list(wanted.values())


# ── Google Tasks API ─────────────────────────────────────────────────────────

def due_rfc3339(d: date | None) -> str | None:
    # Tasks API stores date only; time is ignored. Midnight UTC keeps the calendar date.
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if d else None


class TasksClient:
    def __init__(self, session):
        self.s = session

    def find_list(self, name: str) -> str | None:
        resp = self.s.get(f"{API}/users/@me/lists", params={"maxResults": 100})
        resp.raise_for_status()
        return next((l["id"] for l in resp.json().get("items", []) if l["title"] == name), None)

    def create_list(self, name: str) -> str:
        resp = self.s.post(f"{API}/users/@me/lists", json={"title": name})
        resp.raise_for_status()
        return resp.json()["id"]

    def list_tasks(self, list_id: str) -> list[dict]:
        tasks, page = [], None
        while True:
            params = {"showCompleted": "true", "showHidden": "true", "showDeleted": "true",
                      "maxResults": 100}
            if page:
                params["pageToken"] = page
            resp = self.s.get(f"{API}/lists/{list_id}/tasks", params=params)
            resp.raise_for_status()
            data = resp.json()
            tasks += data.get("items", [])
            page = data.get("nextPageToken")
            if not page:
                return tasks

    def apply(self, list_id: str, action: Action) -> str:
        """Create or update; returns the task id."""
        body = {"title": action.title, "notes": action.notes, "due": due_rfc3339(action.due)}
        if action.kind == "create":
            resp = self.s.post(f"{API}/lists/{list_id}/tasks", json=body)
        else:
            resp = self.s.patch(f"{API}/lists/{list_id}/tasks/{action.task['id']}", json=body)
        resp.raise_for_status()
        return resp.json()["id"]
