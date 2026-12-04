"""TEMPORARY read-only diagnostic: which eBay purchases in import_queue were cancelled/refunded on eBay.
Prints queue ids, amounts and statuses only (no titles/order ids) -- Actions logs are public."""
import os, collections
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
import requests
from shared.db import get_connection
from shared.ebay_auth import get_access_token

NS = {"e": "urn:ebay:apis:eBLBaseComponents"}
URL = "https://api.ebay.com/ws/api.dll"

conn = get_connection()
with conn.cursor() as cur:
    cur.execute("""SELECT id, purchase_date, source_ref, total_cost, COALESCE(group_name,'')
                   FROM import_queue WHERE source='ebay_purchase' ORDER BY purchase_date""")
    rows = cur.fetchall()
conn.close()
print(f"import_queue ebay_purchase rows: {len(rows)}; earliest {rows[0][1]}, latest {rows[-1][1]}")

tok = get_access_token(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"], os.environ["EBAY_REFRESH_TOKEN"])

def txt(el, path):
    return el.findtext(path, namespaces=NS) if el is not None else None

def fetch_window(t0, t1):
    out, page = [], 1
    fmt = "%Y-%m-%dT%H:%M:%S.000Z"
    while True:
        body = f"""<?xml version="1.0" encoding="utf-8"?>
<GetOrdersRequest xmlns="urn:ebay:apis:eBLBaseComponents">
  <CreateTimeFrom>{t0.strftime(fmt)}</CreateTimeFrom><CreateTimeTo>{t1.strftime(fmt)}</CreateTimeTo>
  <OrderRole>Buyer</OrderRole><OrderStatus>All</OrderStatus>
  <Pagination><EntriesPerPage>100</EntriesPerPage><PageNumber>{page}</PageNumber></Pagination>
</GetOrdersRequest>"""
        r = requests.post(URL, data=body.encode(), timeout=90, headers={
            "X-EBAY-API-CALL-NAME": "GetOrders", "X-EBAY-API-SITEID": "0",
            "X-EBAY-API-COMPATIBILITY-LEVEL": "967", "X-EBAY-API-IAF-TOKEN": tok, "Content-Type": "text/xml"})
        root = ET.fromstring(r.content)
        ack = root.findtext("e:Ack", namespaces=NS)
        if ack not in ("Success", "Warning"):
            msgs = [x.findtext("e:ShortMessage", namespaces=NS) for x in root.findall(".//e:Errors", NS)]
            print(f"  window {t0.date()}..{t1.date()} Ack={ack} {msgs}")
            return out
        for o in root.findall(".//e:OrderArray/e:Order", NS):
            refunds = []
            for rf in o.findall(".//e:MonetaryDetails/e:Refunds/e:Refund", NS):
                refunds.append((txt(rf, "e:RefundStatus"), float(txt(rf, "e:RefundAmount") or 0)))
            info = dict(order_status=txt(o, "e:OrderStatus"), cancel=txt(o, "e:CancelStatus"),
                        paid=txt(o, "e:AmountPaid"), refunds=refunds)
            for t in o.findall(".//e:TransactionArray/e:Transaction", NS):
                out.append((t.findtext("e:Item/e:ItemID", namespaces=NS), t.findtext("e:TransactionID", namespaces=NS),
                            t.findtext("e:TransactionPrice", namespaces=NS), info))
        tp = int(root.findtext(".//e:PaginationResult/e:TotalNumberOfPages", namespaces=NS) or 1)
        if page >= tp: return out
        page += 1

start = datetime.combine(rows[0][1], datetime.min.time(), tzinfo=timezone.utc) - timedelta(days=2)
now = datetime.now(timezone.utc)
by_item = collections.defaultdict(list)
t0 = start
while t0 < now:
    t1 = min(t0 + timedelta(days=30), now)
    got = fetch_window(t0, t1)
    print(f"window {t0.date()}..{t1.date()}: {len(got)} transactions")
    for item, tid, price, info in got:
        by_item[item].append((tid, price, info))
    t0 = t1

print("\nqueue_id | date | queue_total | group | eBay order_status | cancel | paid | refunds | FLAG")
flags = collections.Counter(); flagged_total = 0.0
for qid, d, item, total, grp in rows:
    hits = by_item.get(item)
    if not hits:
        flag, st = "NOT_FOUND_ON_EBAY", ("", "", "", "")
    else:
        # pick the transaction whose price best matches; fall back to first
        tid, price, info = hits[0]
        ref_total = sum(a for s, a in info["refunds"])
        st = (info["order_status"], info["cancel"], info["paid"], info["refunds"])
        if info["order_status"] == "Cancelled" or (info["cancel"] not in (None, "NotApplicable", "")) and info["cancel"] != "NotApplicable":
            flag = "CANCELLED"
        elif ref_total > 0:
            flag = "REFUNDED"
        else:
            flag = "ok"
    flags[flag] += 1
    if flag in ("CANCELLED", "REFUNDED"):
        flagged_total += float(total or 0)
    if flag != "ok":
        print(f"{qid} | {d} | {total} | {grp} | {st[0]} | {st[1]} | {st[2]} | {st[3]} | {flag}")
print("\nsummary:", dict(flags), f"| flagged cost total ${flagged_total:,.2f}")
