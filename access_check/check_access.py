"""Read-only check of what the saved eBay sign-ins may do (messages, orders, shipping).

Actions logs are public: prints counts, field names, status words, shipping codes and eBay error codes
only. Never prints tokens, message text, usernames, order numbers or tracking numbers.
Sends nothing. The one send-call probe has no recipient, no listing and no text, so eBay has nothing
to deliver; it only shows whether eBay accepts the sign-in for that call.
"""
import base64
import os
import statistics
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone

import requests

TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
TRADING_URL = "https://api.ebay.com/ws/api.dll"
ORDERS_URL = "https://api.ebay.com/sell/fulfillment/v1/order"
CONVERSATIONS_URL = "https://api.ebay.com/commerce/message/v1/conversation"
FINANCES_URL = "https://apiz.ebay.com/sell/finances/v1/transaction"
BASE = "https://api.ebay.com/oauth/api_scope"
SCOPES = ["", "/sell.fulfillment", "/sell.fulfillment.readonly", "/sell.finances", "/sell.inventory",
          "/sell.marketing", "/commerce.message"]
NS = {"e": "urn:ebay:apis:eBLBaseComponents"}
NOW = datetime.now(timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_dt(raw):
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def mint(refresh, scope=None):
    creds = base64.b64encode(f"{os.environ['EBAY_CLIENT_ID']}:{os.environ['EBAY_CLIENT_SECRET']}".encode()).decode()
    data = {"grant_type": "refresh_token", "refresh_token": refresh}
    if scope:
        data["scope"] = scope
    r = requests.post(TOKEN_URL, headers={"Authorization": f"Basic {creds}"}, data=data, timeout=30)
    body = r.json() if r.content else {}
    return body.get("access_token"), r.status_code, body.get("error")


def trading(token, call, inner):
    xml = (f'<?xml version="1.0" encoding="utf-8"?><{call}Request xmlns="urn:ebay:apis:eBLBaseComponents">'
           f"{inner}</{call}Request>")
    r = requests.post(TRADING_URL, data=xml.encode(), timeout=60, headers={
        "X-EBAY-API-CALL-NAME": call, "X-EBAY-API-SITEID": "0", "X-EBAY-API-COMPATIBILITY-LEVEL": "1395",
        "X-EBAY-API-IAF-TOKEN": token, "Content-Type": "text/xml"})
    root = ET.fromstring(r.content)
    errors = [(e.findtext("e:ErrorCode", namespaces=NS), e.findtext("e:SeverityCode", namespaces=NS),
               e.findtext("e:ShortMessage", namespaces=NS)) for e in root.findall("e:Errors", NS)]
    return root, root.findtext("e:Ack", namespaces=NS), errors


def tag(el):
    return el.tag.split("}")[-1]


def check_scopes(tokens):
    print("== permissions per saved sign-in")
    for name, refresh in tokens.items():
        if not refresh:
            print(f"{name}: not stored in GitHub")
            continue
        for s in SCOPES:
            tok, status, err = mint(refresh, BASE + s)
            print(f"{name}  {s or '/(base)'}: {'granted' if tok else f'no (HTTP {status} {err})'}")


def check_rest_messages(name, token):
    r = requests.get(CONVERSATIONS_URL, params={"conversation_type": "FROM_MEMBERS", "limit": 1},
                     headers={"Authorization": f"Bearer {token}"}, timeout=30)
    try:
        body = r.json()
    except ValueError:
        body = {}
    print(f"{name}  Message API getConversations: HTTP {r.status_code}, "
          f"errors {[(e.get('errorId'), e.get('message')) for e in body.get('errors', [])]}, fields {sorted(body)}")


def headers_in(token, folder, days):
    """All message headers in a folder, in 7-day windows (no text)."""
    out = {}
    for start in range(0, days, 7):
        end = NOW - timedelta(days=start)
        begin = NOW - timedelta(days=min(start + 7, days))
        page = 1
        while True:
            root, ack, errors = trading(token, "GetMyMessages", (
                f"<DetailLevel>ReturnHeaders</DetailLevel><FolderID>{folder}</FolderID>"
                f"<StartTime>{iso(begin)}</StartTime><EndTime>{iso(end)}</EndTime>"
                f"<Pagination><EntriesPerPage>200</EntriesPerPage><PageNumber>{page}</PageNumber></Pagination>"))
            if ack not in ("Success", "Warning"):
                print(f"GetMyMessages folder {folder}: {ack} {errors}")
                return list(out.values())
            msgs = root.findall("e:Messages/e:Message", NS)
            before = len(out)
            for m in msgs:
                out[m.findtext("e:MessageID", namespaces=NS)] = m
            if len(msgs) < 200 or len(out) == before:
                break
            page += 1
    return list(out.values())


def check_trading_messages(name, token, buyers):
    print(f"== reading messages with {name}")
    root, ack, errors = trading(token, "GetMyMessages", "<DetailLevel>ReturnSummary</DetailLevel>")
    s = root.find("e:Summary", NS)
    counts = {tag(c): c.text for c in s if len(c) == 0} if s is not None else {}
    print(f"GetMyMessages summary: {ack} {errors} {counts}")
    inbox, sent = headers_in(token, 0, 30), headers_in(token, 1, 30)
    for label, msgs in (("inbox", inbox), ("sent", sent)):
        print(f"{label}, 30 days: {len(msgs)} messages; types "
              f"{dict(Counter(m.findtext('e:MessageType', namespaces=NS) for m in msgs))}; "
              f"fields {sorted({tag(c) for m in msgs for c in m})}")
    members = [m for m in inbox if (m.findtext("e:Sender", namespaces=NS) or "").lower() != "ebay"]
    from_buyers = [m for m in members if (m.findtext("e:Sender", namespaces=NS) or "").lower() in buyers]
    print(f"from members {len(members)}; sender matches a buyer from the last 90 days of orders: {len(from_buyers)}; "
          f"with a listing number {sum(m.find('e:ItemID', NS) is not None for m in from_buyers)}; "
          f"marked replied {sum(m.findtext('e:Replied', namespaces=NS) == 'true' for m in from_buyers)}; reply allowed "
          f"{sum(m.findtext('e:ResponseDetails/e:ResponseEnabled', namespaces=NS) == 'true' for m in from_buyers)}")
    # Text access: only messages already read, and only whether text came back.
    read = [m for m in (from_buyers or members) if m.findtext("e:Read", namespaces=NS) == "true"][:5]
    if read:
        ids = "".join(f"<MessageID>{m.findtext('e:MessageID', namespaces=NS)}</MessageID>" for m in read)
        root, ack, errors = trading(token, "GetMyMessages",
                                    f"<DetailLevel>ReturnMessages</DetailLevel><MessageIDs>{ids}</MessageIDs>")
        got = root.findall("e:Messages/e:Message", NS)
        print(f"full messages: {ack} {errors}; asked {len(read)}, got {len(got)}; plain text present in "
              f"{sum(bool((m.findtext('e:Content', namespaces=NS) or '').strip()) for m in got)}, html text in "
              f"{sum(bool((m.findtext('e:Text', namespaces=NS) or '').strip()) for m in got)}")
    root, ack, errors = trading(token, "GetMemberMessages", (
        "<MailMessageType>All</MailMessageType>"
        f"<StartCreationTime>{iso(NOW - timedelta(days=30))}</StartCreationTime><EndCreationTime>{iso(NOW)}</EndCreationTime>"
        "<Pagination><EntriesPerPage>100</EntriesPerPage><PageNumber>1</PageNumber></Pagination>"))
    ex = root.findall("e:MemberMessage/e:MemberMessageExchange", NS)
    print(f"GetMemberMessages 30 days: {ack} {errors}; {len(ex)} on page 1; types "
          f"{dict(Counter(m.findtext('e:Question/e:MessageType', namespaces=NS) for m in ex))}; status "
          f"{dict(Counter(m.findtext('e:MessageStatus', namespaces=NS) for m in ex))}")


def paged(url, token, params, key, extra=None):
    out, offset = [], 0
    while True:
        r = requests.get(url, headers={"Authorization": f"Bearer {token}", **(extra or {})},
                         params={**params, "limit": 200, "offset": offset}, timeout=60)
        if r.status_code == 204:
            return out
        if not r.ok:
            print(f"{key}: HTTP {r.status_code} error ids {[e.get('errorId') for e in r.json().get('errors', [])]}")
            return out
        batch = r.json().get(key, [])
        out += batch
        offset += len(batch)
        if not batch or offset >= r.json().get("total", 0):
            return out


def check_orders(token, orders):
    print("== orders and shipping")
    recent = [o for o in orders if parse_dt(o["creationDate"]) > NOW - timedelta(days=30)]
    print(f"orders 90 days: {len(orders)}; 30 days: {len(recent)}; buyer username present "
          f"{sum(bool((o.get('buyer') or {}).get('username')) for o in recent)}")
    print(f"30 days by status {dict(Counter(o.get('orderFulfillmentStatus') for o in recent))}; "
          f"cancelled {sum((o.get('cancelStatus') or {}).get('cancelState') == 'CANCELED' for o in recent)}")

    def bought(o):
        return next((i.get("shippingStep", {}).get("shippingServiceCode")
                     for i in o.get("fulfillmentStartInstructions", [])), None)

    print(f"service the buyer chose: {dict(Counter(bought(o) for o in recent))}")
    labels = {}
    for t in paged(FINANCES_URL, token, {"filter": f"transactionDate:[{iso(NOW - timedelta(days=30))}..{iso(NOW)}],"
                                         "transactionType:{SHIPPING_LABEL}"}, "transactions",
                   {"X-EBAY-C-MARKETPLACE-ID": "EBAY_US"}):
        if t.get("orderId") and t.get("bookingEntry") == "DEBIT":
            labels.setdefault(t["orderId"], []).append(t)
    print(f"eBay label charges in 30 days: orders with one {len(labels)}")
    used, fields, lag, tracked, no_track, pattern = Counter(), set(), [], 0, 0, Counter()
    for o in recent:
        if o.get("orderFulfillmentStatus") == "NOT_STARTED":
            continue
        r = requests.get(f"{ORDERS_URL}/{o['orderId']}/shipping_fulfillment",
                         headers={"Authorization": f"Bearer {token}"}, timeout=30)
        if not r.ok:
            used[f"HTTP {r.status_code}"] += 1
            continue
        for f in r.json().get("fulfillments", []):
            fields |= set(f)
            num = f.get("shipmentTrackingNumber") or ""
            tracked, no_track = tracked + bool(num), no_track + (not num)
            shape = "ESUS" if num.upper().startswith("ESUS") else f"{len(num)} characters"
            used[(bought(o), f.get("shippingCarrierCode"), f.get("shippingServiceCode"), shape)] += 1
            if o["orderId"] in labels and f.get("shippedDate"):
                bought_at = min(parse_dt(t["transactionDate"]) for t in labels[o["orderId"]])
                lag.append((parse_dt(f["shippedDate"]) - bought_at).total_seconds() / 60)
    print(f"shipment fields {sorted(fields)}; with tracking {tracked}, without {no_track}")
    for k, n in used.most_common():
        print(f"  {n} x (chosen, carrier, service, tracking shape) = {k}")
    if lag:
        print(f"shipped time minus label charge time, minutes: n {len(lag)}, min {min(lag):.1f}, "
              f"median {statistics.median(lag):.1f}, max {max(lag):.1f}")
    waiting = [o for o in recent if o.get("orderFulfillmentStatus") == "NOT_STARTED"]
    print(f"not shipped yet {len(waiting)}, of which have an eBay label charge {sum(o['orderId'] in labels for o in waiting)}")


def check_send_call(name, token):
    print(f"== send call, empty request, {name} (no recipient, listing or text)")
    for label, tok in (("made-up sign-in", "not-a-real-token"), ("real sign-in", token)):
        _, ack, errors = trading(tok, "AddMemberMessageAAQToPartner", "")
        print(f"{label}: {ack} {errors}")


def main():
    tokens = {n: os.environ.get(n, "") for n in ("READ", "SCHEDULER", "WRITE")}
    check_scopes(tokens)
    access = {n: mint(t)[0] for n, t in tokens.items() if t}
    access = {n: t for n, t in access.items() if t}
    print("== newer Message API")
    for n, t in access.items():
        check_rest_messages(n, t)
    ids = {}
    for n, t in access.items():
        root, ack, errors = trading(t, "GetUser", "")
        ids[n] = root.findtext("e:User/e:UserID", namespaces=NS)
        print(f"{n} GetUser: {ack} {errors}")
    print(f"sign-ins on the same eBay account: {len(set(ids.values())) == 1}")
    orders = paged(ORDERS_URL, access["READ"],
                   {"filter": f"creationdate:[{iso(NOW - timedelta(days=89))}..{iso(NOW)}]"}, "orders")
    buyers = {((o.get("buyer") or {}).get("username") or "").lower() for o in orders} - {""}
    check_orders(access["READ"], orders)
    check_trading_messages("READ", access["READ"], buyers)
    check_send_call("READ", access["READ"])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # a full traceback could print an order number from a URL
        tb = exc.__traceback__
        while tb.tb_next and tb.tb_next.tb_frame.f_code.co_filename == __file__:
            tb = tb.tb_next
        raise SystemExit(f"stopped: {type(exc).__name__} at line {tb.tb_lineno}") from None
